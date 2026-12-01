import pytest

from jobs import services
from jobs.models import AuditEvent, TransferJob
from jobs.preflight import Credentials
from jobs.services import ArchiveMissing, JobSpec
from omero_transfer.errors import NotGroupMember

PASSWORD = "s3cret-pw"


@pytest.fixture
def spec(source, target):
    return JobSpec(
        source=source, target=target, source_group="src-lab",
        target_group="dst-lab", object_spec=" Dataset:1 ", merge=True,
    )  # fmt: skip


def submit(user, spec, notes=()):
    """submit_job after a successful preflight: the source session exists."""
    from django.conf import settings

    session = settings.TRANSFER_ARCHIVE_ROOT / "preflight-test"
    session.mkdir()
    (session / "session-file").write_text("key")
    return services.submit_job(user, spec, "alice", session, notes=notes)


def at_awaiting_target_login(job):
    job.move_to("packing")
    job.move_to("awaiting_target_login")
    job.workdir.mkdir(parents=True, exist_ok=True)
    job.archive_path.write_bytes(b"zip")
    return job


def test_submit_moves_session_into_job(user, spec, omero, enqueued, archive_root):
    job = submit(user, spec)

    assert (job.session_dir("source") / "session-file").read_text() == "key"
    assert not (archive_root / "preflight-test").exists()
    assert omero.calls == []  # no second login
    assert enqueued == [("jobs.tasks.run_pack", job.pk)]
    job.refresh_from_db()
    assert job.status == "queued"
    assert job.object_spec == "Dataset:1"
    assert job.source_user_label == "alice"
    assert job.rq_job_id == "rq-1"
    assert AuditEvent.objects.get().action == "job_submitted"
    assert job.workdir.stat().st_mode & 0o777 == 0o700


def test_submit_rejects_bad_object(user, spec, enqueued):
    bad = JobSpec(**{**spec.__dict__, "object_spec": "Dataset 1"})

    with pytest.raises(ValueError):
        submit(user, bad)

    assert TransferJob.objects.count() == 0


def test_submit_logs_notes(user, spec, enqueued):
    job = submit(user, spec, notes=["estimated: 1 KiB"])

    assert job.lines.first().text == "estimated: 1 KiB"


def test_target_login_moves_to_unpacking(job, user, omero, enqueued):
    at_awaiting_target_login(job)

    services.provide_target_login(job, user, Credentials("bob", PASSWORD))

    job.refresh_from_db()
    assert job.status == "unpacking"
    assert job.target_user_label == "bob"
    assert omero.calls[0][0] == str(job.session_dir("target"))
    assert enqueued == [("jobs.tasks.run_unpack", job.pk)]
    assert AuditEvent.objects.get().action == "target_login"


def test_target_login_wrong_state_raises(job, user, omero, enqueued):
    with pytest.raises(services.WrongState):
        services.provide_target_login(job, user, Credentials("bob", PASSWORD))
    assert omero.calls == []


def test_target_login_needs_archive(job, user, omero, enqueued):
    at_awaiting_target_login(job).archive_path.unlink()

    with pytest.raises(ArchiveMissing):
        services.provide_target_login(job, user, Credentials("bob", PASSWORD))


def test_cancel_queued_is_immediate(job, user, omero):
    job.session_dir("source").mkdir(parents=True)

    services.cancel_job(job, user)

    job.refresh_from_db()
    assert job.status == "cancelled"
    assert job.finished_at is not None
    assert not job.workdir.exists()
    assert "logout" in omero.commands()
    assert AuditEvent.objects.get().action == "job_cancelled"


def test_cancel_packing_sets_flag(job, user, omero):
    job.move_to("packing")

    services.cancel_job(job, user)

    job.refresh_from_db()
    assert job.status == "packing"
    assert job.cancel_requested is True


def test_cancel_finished_job_raises(job, user, omero):
    job.move_to("cancelled")
    with pytest.raises(services.WrongState):
        services.cancel_job(job, user)


def test_retry_unpack_needs_archive(job, user):
    job.move_to("packing")
    job.move_to("failed", pack_finished_at="2026-11-30T12:00:00Z")

    with pytest.raises(ArchiveMissing, match="the archive is gone"):
        services.retry_unpack(job, user)
    job.refresh_from_db()
    assert job.status == "failed"


def test_retry_unpack_needs_finished_pack(job, user):
    job.move_to("failed")
    with pytest.raises(services.WrongState):
        services.retry_unpack(job, user)


def test_retry_unpack_moves_to_awaiting_target_login(job, user):
    at_awaiting_target_login(job)
    job.move_to("unpacking")
    job.move_to("failed", pack_finished_at="2026-11-30T12:00:00Z", error_message="boom")

    services.retry_unpack(job, user)

    job.refresh_from_db()
    assert job.status == "awaiting_target_login"
    assert job.error_message == ""
    assert "not removed" in job.lines.last().text
    assert AuditEvent.objects.get().action == "unpack_retried"


def test_confirm_deletes_archive(job, user):
    at_awaiting_target_login(job)
    job.move_to("unpacking")
    job.move_to("awaiting_verification")

    services.confirm_result(job, user)

    job.refresh_from_db()
    assert job.status == "completed"
    assert job.archive_deleted_at is not None and job.finished_at is not None
    assert not job.workdir.exists()
    assert set(AuditEvent.objects.values_list("action", flat=True)) == {
        "result_confirmed", "archive_deleted",
    }  # fmt: skip


def test_cancel_racing_the_worker_sets_flag(job, user, omero):
    stale = TransferJob.objects.get(pk=job.pk)
    job.move_to("packing")  # the worker got there first

    services.cancel_job(stale, user)

    job.refresh_from_db()
    assert job.status == "packing"
    assert job.cancel_requested is True


def test_cancel_unstarted_unpack_is_immediate(job, user, omero):
    at_awaiting_target_login(job)
    job.move_to("unpacking")

    services.cancel_job(job, user)

    job.refresh_from_db()
    assert job.status == "cancelled"
    assert not job.workdir.exists()


def test_cancel_flag_is_cleared_when_the_run_ends(job, user, omero):
    job.move_to("packing")
    services.cancel_job(job, user)
    job.refresh_from_db()

    job.move_to("awaiting_target_login")  # the pack finished anyway

    job.refresh_from_db()
    assert job.cancel_requested is False


def test_retry_unpack_clears_previous_attempt(job, user):
    at_awaiting_target_login(job)
    job.move_to("unpacking", unpack_started_at="2026-11-30T12:00:00Z")
    job.move_to("failed", pack_finished_at="2026-11-30T11:00:00Z")

    services.retry_unpack(job, user)

    job.refresh_from_db()
    assert job.unpack_started_at is None


def test_failed_target_login_leaves_no_session(job, user, omero, enqueued):
    at_awaiting_target_login(job)
    omero.bad_groups["dst-lab"] = "omero.SecurityViolation: not a member"

    with pytest.raises(NotGroupMember):
        services.provide_target_login(job, user, Credentials("bob", PASSWORD))

    assert "logout" in omero.commands()
    assert not job.session_dir("target").exists()
    assert job.archive_path.exists()


def test_logout_sessions_skips_token_side(job, omero):
    job.session_dir("source").mkdir(parents=True)
    job.session_dir("target").mkdir(parents=True)
    TransferJob.objects.filter(pk=job.pk).update(target_user_label="(session token)")
    job.refresh_from_db()

    services.logout_sessions(job)

    logouts = [d for d, args in omero.calls if args == ["logout"]]
    assert logouts == [str(job.session_dir("source"))]
