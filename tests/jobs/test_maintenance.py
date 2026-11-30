from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from jobs import maintenance
from jobs.models import AuditEvent, TransferJob


def reload(job):
    return TransferJob.objects.get(pk=job.pk)


@pytest.fixture
def queued(job):
    job.session_dir("source").mkdir(parents=True)
    return job


def with_archive(job, status, **fields):
    job.workdir.mkdir(parents=True, exist_ok=True)
    job.archive_path.write_bytes(b"zip")
    TransferJob.objects.filter(pk=job.pk).update(status=status, **fields)
    return reload(job)


def test_keepalive_touches_queued_sessions(queued, omero):
    assert maintenance.keepalive_sessions() == 1

    assert omero.calls == [(str(queued.session_dir("source")), ["sessions", "group"])]
    assert reload(queued).status == "queued"


def test_keepalive_ignores_running_and_finished_jobs(job, omero):
    job.move_to("packing")

    assert maintenance.keepalive_sessions() == 0
    assert omero.calls == []


def test_keepalive_fails_job_whose_session_expired(queued, omero):
    omero.alive = False

    assert maintenance.keepalive_sessions() == 0

    job = reload(queued)
    assert job.status == "failed"
    assert job.error_message == (
        "the session on src.example.org expired while waiting in the queue; "
        "submit the transfer again"
    )
    assert not job.workdir.exists()


def test_keepalive_sends_unpacking_back_to_login(job, omero):
    job = with_archive(job, "unpacking")
    job.session_dir("target").mkdir(parents=True)
    omero.alive = False

    maintenance.keepalive_sessions()

    job = reload(job)
    assert job.status == "awaiting_target_login"
    assert "log in to the target again" in job.lines.last().text
    assert job.archive_path.exists()


def test_keepalive_leaves_started_unpack_alone(job, omero):
    job = with_archive(job, "unpacking", unpack_started_at=timezone.now())

    assert maintenance.keepalive_sessions() == 0
    assert omero.calls == []


@pytest.mark.parametrize(
    ("status", "anchor", "new_status"),
    [
        ("awaiting_target_login", "pack_finished_at", "failed"),
        ("awaiting_verification", "unpack_finished_at", "awaiting_verification"),
        ("failed", "finished_at", "failed"),
    ],
)
def test_purge_after_retention(job, status, anchor, new_status, settings):
    settings.TRANSFER_RETENTION_DAYS = 7
    now = timezone.now()
    job = with_archive(job, status, **{anchor: now - timedelta(days=8)})

    assert maintenance.purge_expired(now) == [job.pk]

    job = reload(job)
    assert job.status == new_status
    assert job.archive_deleted_at == now
    assert not job.workdir.exists()
    assert AuditEvent.objects.filter(action="archive_expired").count() == 1


def test_purge_keeps_recent_archives(job):
    now = timezone.now()
    job = with_archive(
        job, "awaiting_verification", unpack_finished_at=now - timedelta(days=6)
    )

    assert maintenance.purge_expired(now) == []
    assert job.archive_path.exists()


def test_purge_is_done_once(job):
    now = timezone.now()
    with_archive(job, "failed", finished_at=now - timedelta(days=8))
    maintenance.purge_expired(now)

    assert maintenance.purge_expired(now + timedelta(hours=1)) == []


def test_expired_waiting_job_says_why(job):
    now = timezone.now()
    job = with_archive(
        job, "awaiting_target_login", pack_finished_at=now - timedelta(days=8)
    )

    maintenance.purge_expired(now)

    assert reload(job).error_message == (
        "the archive was deleted after 7 days without a target login"
    )


def test_maintain_once_runs_both(monkeypatch):
    ran = []
    monkeypatch.setattr(maintenance, "keepalive_sessions", lambda: ran.append("k") or 0)
    monkeypatch.setattr(maintenance, "purge_expired", lambda now: ran.append("p") or [])

    call_command("maintain", "--once")

    assert ran == ["k", "p"]
