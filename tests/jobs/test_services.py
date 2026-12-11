import uuid
from pathlib import Path

import pytest
from django.utils import timezone

from jobs import lifecycle, services
from jobs.models import AuditEvent, TransferJob
from jobs.preflight import Credentials
from jobs.services import AlreadySubmitted, ArchiveMissing, JobSpec
from omero_transfer.errors import NotGroupMember
from omero_transfer.secrets import TOKEN_LABEL

PASSWORD = "s3cret-pw"


@pytest.fixture
def spec(source, target):
    return JobSpec(
        source=source, target=target, source_group="src-lab",
        target_group="dst-lab", object_spec=" Dataset:1 ", merge=True,
    )  # fmt: skip


def submit(user, spec, notes=(), submission_id=None, name="preflight-test"):
    """submit_job after a successful preflight: the source session exists."""
    from django.conf import settings

    session = settings.TRANSFER_ARCHIVE_ROOT / name
    session.mkdir()
    (session / "session-file").write_text("key")
    return services.submit_job(
        user, spec, "alice", session, notes=notes, submission_id=submission_id
    )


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


def test_submit_keeps_the_target_login_from_the_form(
    user, spec, omero, enqueued, archive_root
):
    target_session = archive_root / "preflight-target"
    target_session.mkdir()
    (target_session / "session-file").write_text("target-key")
    session = archive_root / "preflight-source"
    session.mkdir()

    job = services.submit_job(
        user,
        spec,
        "alice",
        session,
        target_session=target_session,
        target_user_label=TOKEN_LABEL,
    )

    assert (job.session_dir("target") / "session-file").read_text() == "target-key"
    assert not target_session.exists()
    job.refresh_from_db()
    assert job.keeps_session_open("target")  # never logged out by the app


def kept_login(job):
    at_awaiting_target_login(job)
    job.session_dir("target").mkdir(parents=True)
    TransferJob.objects.filter(pk=job.pk).update(target_user_label=TOKEN_LABEL)
    job.refresh_from_db()
    return job


def test_unpack_starts_with_the_kept_login(job, enqueued, rq_ids_at_enqueue):
    kept_login(job)

    assert services.unpack_with_kept_login(job) is True

    job.refresh_from_db()
    assert job.status == "unpacking"
    assert enqueued == [("jobs.tasks.run_unpack", job.pk)]
    assert rq_ids_at_enqueue == [(job.pk, "rq-1", "rq-1")]
    event = AuditEvent.objects.get()
    assert (event.action, event.actor, event.detail) == (
        "target_login",
        None,
        {"reused": "True"},
    )
    assert "from the form" in job.lines.last().text


def test_no_kept_login_leaves_the_job_waiting(job, enqueued):
    at_awaiting_target_login(job)

    assert services.unpack_with_kept_login(job) is False

    job.refresh_from_db()
    assert job.status == "awaiting_target_login"
    assert enqueued == []


def test_kept_login_not_used_after_a_cancel(job, enqueued):
    kept_login(job)
    TransferJob.objects.filter(pk=job.pk).update(status="cancelled")

    assert services.unpack_with_kept_login(job) is False
    assert enqueued == []


def test_kept_token_login_is_never_logged_out(job, omero):
    kept_login(job)

    lifecycle.logout_sessions(job)

    assert "logout" not in omero.commands()


def test_submit_saves_rq_id_before_queueing(
    user, spec, omero, enqueued, rq_ids_at_enqueue
):
    job = submit(user, spec)

    assert rq_ids_at_enqueue == [(job.pk, "rq-1", "rq-1")]


def test_target_login_saves_rq_id_before_queueing(
    job, user, omero, enqueued, rq_ids_at_enqueue
):
    at_awaiting_target_login(job)
    TransferJob.objects.filter(pk=job.pk).update(rq_job_id="pack-rq")
    job.refresh_from_db()

    services.provide_target_login(job, user, Credentials("bob", PASSWORD))

    assert rq_ids_at_enqueue == [(job.pk, "rq-1", "rq-1")]


def test_submit_rejects_bad_object(user, spec, enqueued):
    bad = JobSpec(**{**spec.__dict__, "object_spec": "Dataset 1"})

    with pytest.raises(ValueError):
        submit(user, bad)

    assert TransferJob.objects.count() == 0


def test_submit_logs_notes(user, spec, enqueued):
    job = submit(user, spec, notes=["estimated: 1 KiB"])

    assert job.lines.first().text == "estimated: 1 KiB"


def test_same_submission_creates_one_job(user, spec, enqueued, archive_root):
    submission_id = uuid.uuid4()
    first = submit(user, spec, submission_id=submission_id)

    with pytest.raises(AlreadySubmitted) as caught:
        submit(user, spec, submission_id=submission_id, name="preflight-second")

    assert caught.value.job == first
    assert TransferJob.objects.count() == 1
    assert enqueued == [("jobs.tasks.run_pack", first.pk)]
    # The losing request's session is left for the caller to log out.
    assert (archive_root / "preflight-second" / "session-file").exists()


def test_submissions_without_id_are_independent(user, spec, enqueued):
    submit(user, spec)
    submit(user, spec, name="preflight-second")

    assert TransferJob.objects.count() == 2


def test_target_login_moves_to_unpacking(job, user, omero, enqueued):
    at_awaiting_target_login(job)

    services.provide_target_login(job, user, Credentials("bob", PASSWORD))

    job.refresh_from_db()
    assert job.status == "unpacking"
    assert job.target_user_label == "bob"
    login_dir = Path(omero.calls[0][0])
    assert login_dir.parent == job.session_dir("target").parent
    assert login_dir.name.startswith("target-login-")
    assert job.session_dir("target").is_dir()
    assert not login_dir.exists()  # renamed into place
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
    assert list(job.session_dir("target").parent.glob("target-login-*")) == []
    assert job.archive_path.exists()


def test_failed_target_login_keeps_other_session(job, user, omero, enqueued):
    at_awaiting_target_login(job)
    other = job.session_dir("target")
    other.mkdir(parents=True)
    (other / "session").write_text("another request's login")
    omero.bad_groups["dst-lab"] = "omero.SecurityViolation: not a member"

    with pytest.raises(NotGroupMember):
        services.provide_target_login(job, user, Credentials("bob", PASSWORD))

    assert (other / "session").exists()


def test_second_target_login_loses_and_keeps_winner_session(job, user, omero, enqueued):
    at_awaiting_target_login(job)
    first = TransferJob.objects.get(pk=job.pk)
    second = TransferJob.objects.get(pk=job.pk)  # loaded before the first won

    services.provide_target_login(first, user, Credentials("bob", PASSWORD))
    (job.session_dir("target") / "session").write_text("the winner's login")
    with pytest.raises(services.WrongState):
        services.provide_target_login(second, user, Credentials("bob", PASSWORD))

    assert (job.session_dir("target") / "session").exists()
    assert list(job.session_dir("target").parent.glob("target-login-*")) == []
    assert enqueued == [("jobs.tasks.run_unpack", job.pk)]


def test_target_login_cancelled_meanwhile(job, user, omero, enqueued, monkeypatch):
    at_awaiting_target_login(job)
    move_to = TransferJob.move_to

    def cancel_right_after_the_claim(self, status, **kwargs):
        move_to(self, status, **kwargs)
        if status == "unpacking":
            services.cancel_job(TransferJob.objects.get(pk=self.pk), user)

    monkeypatch.setattr(TransferJob, "move_to", cancel_right_after_the_claim)

    with pytest.raises(services.WrongState):
        services.provide_target_login(job, user, Credentials("bob", PASSWORD))

    assert TransferJob.objects.get(pk=job.pk).status == "cancelled"
    assert not job.workdir.exists()
    assert enqueued == []


def test_retry_refuses_archive_already_claimed(job, user):
    at_awaiting_target_login(job)
    job.move_to("unpacking", unpack_started_at=timezone.now())
    job.move_to("failed", pack_finished_at=timezone.now())
    # purge_expired has claimed it and is about to delete the folder.
    TransferJob.objects.filter(pk=job.pk).update(archive_deleted_at=timezone.now())

    with pytest.raises(ArchiveMissing):
        services.retry_unpack(job, user)

    job.refresh_from_db()
    assert job.status == "failed"


def test_logout_sessions_skips_token_side(job, omero):
    job.session_dir("source").mkdir(parents=True)
    job.session_dir("target").mkdir(parents=True)
    TransferJob.objects.filter(pk=job.pk).update(target_user_label="(session token)")
    job.refresh_from_db()

    lifecycle.logout_sessions(job)

    logouts = [d for d, args in omero.calls if args == ["logout"]]
    assert logouts == [str(job.session_dir("source"))]
