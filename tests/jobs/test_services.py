from pathlib import Path

import pytest

from jobs import services
from jobs.models import AuditEvent, JobLogLine, TransferJob
from jobs.services import ArchiveMissing, JobSpec
from omero_transfer.errors import CredentialsRefused

PASSWORD = "s3cret-pw"


@pytest.fixture
def spec(source, target):
    return JobSpec(
        source=source, target=target, source_group="src-lab",
        target_group="dst-lab", object_spec=" Dataset:1 ", merge=True,
    )  # fmt: skip


def submit(user, spec):
    return services.submit_job(user, spec, "alice", PASSWORD)


def at_awaiting_target_login(job):
    job.move_to("packing")
    job.move_to("awaiting_target_login")
    job.workdir.mkdir(parents=True, exist_ok=True)
    job.archive_path.write_bytes(b"zip")
    return job


def test_submit_logs_in_and_enqueues(user, spec, omero, enqueued):
    job = submit(user, spec)

    assert omero.calls[0] == (
        str(job.session_dir("source")),
        ["login", "-u", "alice", "-s", "src.example.org", "-p", "4064",
         "-g", "src-lab", "-w", PASSWORD],
    )  # fmt: skip
    assert enqueued == [("jobs.tasks.run_pack", job.pk)]
    job.refresh_from_db()
    assert job.status == "queued"
    assert job.object_spec == "Dataset:1"
    assert job.source_user_label == "alice"
    assert job.rq_job_id == "rq-1"
    assert AuditEvent.objects.get().action == "job_submitted"
    assert job.workdir.stat().st_mode & 0o777 == 0o700


def test_submit_does_not_log_out(user, spec, omero, enqueued):
    submit(user, spec)

    assert "logout" not in omero.commands()


def test_submit_refused_login_leaves_nothing(user, spec, omero, enqueued, archive_root):
    omero.refuse_login = True

    with pytest.raises(CredentialsRefused):
        submit(user, spec)

    assert TransferJob.objects.count() == 0
    assert list(archive_root.iterdir()) == []
    assert enqueued == []


def test_submit_rejects_bad_object_before_login(user, spec, omero, enqueued):
    bad = JobSpec(**{**spec.__dict__, "object_spec": "Dataset 1"})

    with pytest.raises(ValueError):
        submit(user, bad)

    assert omero.calls == []


def test_password_not_stored(user, spec, omero, enqueued):
    job = submit(user, spec)

    for model in (TransferJob, JobLogLine, AuditEvent):
        for row in model.objects.values():
            assert PASSWORD not in repr(row)
    for path in Path(job.workdir).rglob("*"):
        if path.is_file():
            assert PASSWORD not in path.read_text(errors="replace")


def test_target_login_moves_to_unpacking(job, user, omero, enqueued):
    at_awaiting_target_login(job)

    services.provide_target_login(job, user, "bob", PASSWORD)

    job.refresh_from_db()
    assert job.status == "unpacking"
    assert job.target_user_label == "bob"
    assert omero.calls[0][0] == str(job.session_dir("target"))
    assert enqueued == [("jobs.tasks.run_unpack", job.pk)]
    assert AuditEvent.objects.get().action == "target_login"


def test_target_login_wrong_state_raises(job, user, omero, enqueued):
    with pytest.raises(services.WrongState):
        services.provide_target_login(job, user, "bob", PASSWORD)
    assert omero.calls == []


def test_target_login_needs_archive(job, user, omero, enqueued):
    at_awaiting_target_login(job).archive_path.unlink()

    with pytest.raises(ArchiveMissing):
        services.provide_target_login(job, user, "bob", PASSWORD)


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
