from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from jobs import maintenance, services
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
    assert maintenance.keepalive_sessions({}) == 1

    assert omero.calls == [(str(queued.session_dir("source")), ["sessions", "group"])]
    assert reload(queued).status == "queued"


def test_keepalive_ignores_running_and_finished_jobs(job, omero):
    job.move_to("packing")

    assert maintenance.keepalive_sessions({}) == 0
    assert omero.calls == []


def test_keepalive_fails_job_whose_session_expired(queued, omero):
    omero.alive = False
    strikes = {}

    assert maintenance.keepalive_sessions(strikes) == 0
    assert reload(queued).status == "queued"  # one failure may be a network blip
    maintenance.keepalive_sessions(strikes)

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

    strikes = {}
    maintenance.keepalive_sessions(strikes)
    maintenance.keepalive_sessions(strikes)

    job = reload(job)
    assert job.status == "awaiting_target_login"
    assert "log in to the target again" in job.lines.last().text
    assert job.archive_path.exists()


def test_keepalive_leaves_started_unpack_alone(job, omero):
    job = with_archive(job, "unpacking", unpack_started_at=timezone.now())

    assert maintenance.keepalive_sessions({}) == 0
    assert omero.calls == []


@pytest.mark.parametrize(
    ("status", "anchor", "new_status"),
    [
        ("awaiting_target_login", "awaiting_login_since", "failed"),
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
        job, "awaiting_target_login", awaiting_login_since=now - timedelta(days=8)
    )

    maintenance.purge_expired(now)

    assert reload(job).error_message == (
        "the archive was deleted after 7 days without a target login"
    )


def test_maintain_once_runs_all(monkeypatch):
    ran = []
    monkeypatch.setattr(
        maintenance, "keepalive_sessions", lambda s: ran.append("k") or 0
    )
    monkeypatch.setattr(maintenance, "reconcile_with_queue", lambda s: ran.append("r"))
    monkeypatch.setattr(maintenance, "purge_expired", lambda now: ran.append("p") or [])
    monkeypatch.setattr(
        maintenance, "remind_before_purge", lambda now: ran.append("m") or []
    )
    monkeypatch.setattr(
        maintenance, "purge_orphan_logins", lambda now: ran.append("o") or []
    )

    call_command("maintain", "--once")

    assert ran == ["k", "r", "p", "m", "o"]


def with_form_target_login(job, status):
    job.session_dir("target").mkdir(parents=True)
    TransferJob.objects.filter(pk=job.pk).update(status=status)
    return reload(job)


@pytest.mark.parametrize("status", ["queued", "packing"])
def test_keepalive_touches_the_target_login_from_the_form(job, omero, status):
    job = with_form_target_login(job, status)

    maintenance.keepalive_sessions({})

    target = str(job.session_dir("target"))
    assert (target, ["sessions", "group"]) in omero.calls


def test_keepalive_counts_source_and_target_separately(queued, omero):
    job = with_form_target_login(queued, "queued")
    omero.alive = False
    strikes = {}

    assert maintenance.keepalive_sessions(strikes) == 0

    assert strikes == {job.pk: 1, (job.pk, "target"): 1}


def test_lost_form_target_login_is_dropped_and_the_pack_goes_on(job, omero):
    job = with_form_target_login(job, "packing")
    omero.alive = False
    strikes = {}

    maintenance.keepalive_sessions(strikes)
    assert job.session_dir("target").exists()  # one failure may be a network blip
    maintenance.keepalive_sessions(strikes)

    job = reload(job)
    assert job.status == "packing"
    assert not job.session_dir("target").exists()
    assert strikes == {}
    assert job.lines.last().text == (
        "the login to dst.example.org from the form expired; "
        "log in to the target after the pack"
    )


def test_keepalive_success_resets_strikes(queued, omero):
    strikes = {queued.pk: 1}

    maintenance.keepalive_sessions(strikes)

    assert strikes == {}


@pytest.fixture
def rq_state(monkeypatch, enqueued):
    state = {"running": set(), "pending": set()}
    monkeypatch.setattr("jobs.queue.running_job_ids", lambda: state["running"])
    monkeypatch.setattr("jobs.queue.job_pending", lambda i: i in state["pending"])
    return state


def test_reconcile_fails_pack_whose_worker_died(job, omero, rq_state):
    job.move_to("packing", rq_job_id="rq-dead")
    job.workdir.mkdir(parents=True)

    maintenance.reconcile_with_queue(set())

    job = reload(job)
    assert job.status == "failed"
    assert job.error_message == "the worker stopped unexpectedly; see the log"
    assert not job.workdir.exists()


def test_reconcile_keeps_archive_of_dead_unpack(job, omero, rq_state):
    now = timezone.now()
    job = with_archive(
        job, "unpacking", pack_finished_at=now, unpack_started_at=now, rq_job_id="x"
    )

    maintenance.reconcile_with_queue(set())

    job = reload(job)
    assert job.status == "failed"
    assert job.archive_path.exists()


def test_reconcile_leaves_running_job_alone(job, rq_state):
    job.move_to("packing", rq_job_id="rq-1")
    rq_state["running"].add("rq-1")

    maintenance.reconcile_with_queue(set())

    assert reload(job).status == "packing"


def test_reconcile_spares_job_that_starts_meanwhile(queued, monkeypatch, enqueued):
    TransferJob.objects.filter(pk=queued.pk).update(rq_job_id="rq-1")

    def sampled_just_before_the_worker_took_it():
        TransferJob.objects.filter(pk=queued.pk).update(status="packing")
        return set()

    monkeypatch.setattr(
        "jobs.queue.running_job_ids", sampled_just_before_the_worker_took_it
    )
    monkeypatch.setattr("jobs.queue.job_pending", lambda i: True)

    maintenance.reconcile_with_queue(set())

    assert reload(queued).status == "packing"
    assert queued.workdir.exists()


def test_purge_skips_job_retried_meanwhile(job):
    old = timezone.now() - timedelta(days=30)
    failed = with_archive(job, "failed", finished_at=old, pack_finished_at=old)
    TransferJob.objects.filter(pk=job.pk).update(status="awaiting_target_login")

    assert not maintenance._claim_archive(failed, "failed", timezone.now())

    job = reload(job)
    assert job.archive_deleted_at is None
    assert job.archive_path.exists()


def test_reconcile_requeues_lost_waiting_job(job, rq_state, enqueued):
    TransferJob.objects.filter(pk=job.pk).update(rq_job_id="lost")
    lost = set()

    maintenance.reconcile_with_queue(lost)
    maintenance.reconcile_with_queue(lost)

    assert enqueued == [("jobs.tasks.run_pack", job.pk)]
    assert reload(job).rq_job_id == "rq-1"
    assert lost == set()


def test_reconcile_saves_rq_id_before_requeueing(
    job, rq_state, enqueued, rq_ids_at_enqueue
):
    TransferJob.objects.filter(pk=job.pk).update(rq_job_id="lost")
    lost = set()

    maintenance.reconcile_with_queue(lost)
    maintenance.reconcile_with_queue(lost)

    assert rq_ids_at_enqueue == [(job.pk, "rq-1", "rq-1")]


def test_reconcile_waits_one_round_before_requeueing(job, rq_state, enqueued):
    # submit_job and provide_target_login make a job wait a moment before its
    # session and rq id are in place; one round apart is far longer than that.
    TransferJob.objects.filter(pk=job.pk).update(rq_job_id="")
    lost = set()

    maintenance.reconcile_with_queue(lost)

    assert enqueued == []
    assert lost == {job.pk}


def test_reconcile_forgets_job_that_is_queued_again(job, rq_state, enqueued):
    TransferJob.objects.filter(pk=job.pk).update(rq_job_id="rq-9")
    lost = {job.pk}  # seen lost last round
    rq_state["pending"].add("rq-9")  # its rq id was saved meanwhile

    maintenance.reconcile_with_queue(lost)

    assert enqueued == []
    assert lost == set()


def test_reconcile_leaves_pending_waiting_job(job, rq_state, enqueued):
    TransferJob.objects.filter(pk=job.pk).update(rq_job_id="rq-9")
    rq_state["pending"].add("rq-9")

    maintenance.reconcile_with_queue(set())

    assert enqueued == []


def test_retry_restarts_retention_clock(job, user):
    # G1: a retry days after the pack must not lose the archive at once.
    now = timezone.now()
    job = with_archive(
        job, "failed",
        pack_finished_at=now - timedelta(days=9),
        finished_at=now - timedelta(days=4),
    )  # fmt: skip

    services.retry_unpack(job, user)

    assert maintenance.purge_expired(timezone.now()) == []
    assert job.archive_path.exists()
