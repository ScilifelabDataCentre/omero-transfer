import logging
import os
import time
from datetime import timedelta

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from jobs import health, maintenance


class _Redis:
    def __init__(self, up=True):
        self.up = up

    def ping(self):
        if not self.up:
            raise ConnectionError("connection refused")
        return True


@pytest.fixture
def services(monkeypatch, db):
    state = {"redis": _Redis(), "workers": 1}
    monkeypatch.setattr(health.django_rq, "get_connection", lambda q: state["redis"])
    monkeypatch.setattr(health, "worker_count", lambda: state["workers"])
    return state


def test_healthy_when_everything_runs(services):
    health.beat()

    assert health.problems() == []
    call_command("health")


def test_scheduler_that_never_ran(services):
    assert health.problems() == ["the scheduler (manage.py maintain) has not run"]
    with pytest.raises(CommandError):
        call_command("health")


def test_stale_scheduler_heartbeat(services, settings, monkeypatch):
    settings.TRANSFER_KEEPALIVE_SECONDS = 120
    health.beat()
    later = time.time() + 400
    monkeypatch.setattr(health.time, "time", lambda: later)

    assert health.problems() == [
        "the scheduler's last round was 400 s ago (limit 360 s)"
    ]


def test_no_worker(services):
    health.beat()
    services["workers"] = 0

    assert health.problems() == ["no worker is listening on the transfers queue"]


def test_redis_down(services):
    services["redis"].up = False

    assert health.problems() == ["redis unreachable: connection refused"]


def test_maintain_beats(monkeypatch, db):
    for name in (
        "keepalive_sessions",
        "reconcile_with_queue",
        "purge_expired",
        "remind_before_purge",
        "purge_orphan_logins",
    ):
        monkeypatch.setattr(maintenance, name, lambda *a: [] if a else 0)

    call_command("maintain", "--once")

    assert health.heartbeat_age() is not None


def test_orphan_logins_are_purged(archive_root):
    now = timezone.now()
    old = archive_root / "preflight-old"
    old.mkdir()
    (old / "session").write_text("key")
    hour_ago = (now - timedelta(hours=1)).timestamp()
    os.utime(old, (hour_ago, hour_ago))
    recent = archive_root / "preflight-recent"
    recent.mkdir()
    job_dir = archive_root / "job-1"
    job_dir.mkdir()
    os.utime(job_dir, (hour_ago, hour_ago))

    assert maintenance.purge_orphan_logins(now) == ["preflight-old"]

    assert not old.exists()
    assert recent.exists() and job_dir.exists()


def test_errors_reach_stdout(settings):
    logger = logging.getLogger("django.request")

    assert settings.LOGGING["loggers"]["django.request"]["handlers"] == ["console"]
    assert logger.isEnabledFor(logging.ERROR)
