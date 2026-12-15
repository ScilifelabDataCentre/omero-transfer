"""Periodic upkeep, run by `manage.py maintain` (the scheduler service).

OMERO closes a session after 10 idle minutes and users can raise that to
100 at most, while a job may wait in the queue for hours. Touching the
waiting sessions every 2 minutes keeps them open without storing any
password. Jobs the queue lost (worker crash, Redis restart) are failed or
put back. Archives nobody comes back for are deleted after the retention
period.
"""

import shutil
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings

from jobs import audit, lifecycle, notify, queue
from jobs.lifecycle import delete_workdir
from jobs.models import InvalidTransition, TransferJob
from omero_transfer.hosts import host_only


def keepalive_sessions(strikes: dict[int | tuple[int, str], int]) -> int:
    """Touch every waiting session; returns how many are alive.

    ``strikes`` counts consecutive failed touches per job and is kept by the
    caller between runs: one failure may be a network blip, two in a row
    (one interval apart) mean the session is gone.
    """
    kept = _keep_form_target_logins(strikes)
    for job in _waiting_jobs():
        side, server = (
            ("source", job.source) if job.status == "queued" else ("target", job.target)
        )
        if server.cli(job.session_dir(side)).is_alive():
            strikes.pop(job.pk, None)
            kept += 1
            continue
        strikes[job.pk] = strikes.get(job.pk, 0) + 1
        if strikes[job.pk] < 2:
            continue
        strikes.pop(job.pk)
        try:
            _session_lost(job, server)
        except InvalidTransition:
            pass  # the worker picked it up meanwhile
    return kept


def _keep_form_target_logins(strikes: dict[int | tuple[int, str], int]) -> int:
    """Touch the target login kept from the form until the pack is done.

    A lost one is only dropped: the job goes on, and the user is asked to log
    in to the target after the pack, as without it.
    """
    kept = 0
    jobs = TransferJob.objects.select_related("target")
    for job in jobs.filter(status__in=("queued", "packing")):
        session_dir = job.session_dir("target")
        if not session_dir.exists():
            continue
        key = (job.pk, "target")
        if job.target.cli(session_dir).is_alive():
            strikes.pop(key, None)
            kept += 1
            continue
        strikes[key] = strikes.get(key, 0) + 1
        if strikes[key] < 2:
            continue
        strikes.pop(key)
        shutil.rmtree(session_dir, ignore_errors=True)
        job.log(
            f"the login to {host_only(job.target.host)} from the form expired; "
            "log in to the target after the pack"
        )
    return kept


def reconcile_with_queue(lost: set[int]) -> None:
    """Fix jobs the queue lost: after a worker crash or a Redis restart.

    ``lost`` holds the waiting jobs found without an rq job last round and is
    kept by the caller between rounds.
    """
    # Jobs first, workers second: a worker registers its rq job before the job
    # moves to packing or unpacking, so a job that starts in between is seen.
    jobs = list(_running_jobs())
    running = queue.running_job_ids()
    for job in jobs:
        if job.rq_job_id in running:
            continue
        try:
            lifecycle.fail(
                job,
                "the worker stopped unexpectedly; see the log",
                logout=True,
                # A partial pack; a finished one can be retried.
                delete=job.pack_finished_at is None,
            )
        except InvalidTransition:
            continue  # it finished meanwhile
    # submit_job and provide_target_login make a job wait a moment before its
    # session and rq id are in place, so only a job lost two rounds running
    # is queued again.
    waiting = list(_waiting_jobs())
    still_lost = {job.pk for job in waiting if not queue.job_pending(job.rq_job_id)}
    for job in waiting:
        if job.pk in still_lost and job.pk in lost:
            task = (
                "jobs.tasks.run_pack"
                if job.status == "queued"
                else "jobs.tasks.run_unpack"
            )
            job.rq_job_id = queue.new_job_id()
            job.save(update_fields=["rq_job_id"])  # before queueing, see enqueue
            queue.enqueue(task, job.pk, job_id=job.rq_job_id)
            still_lost.discard(job.pk)
    lost.clear()
    lost.update(still_lost)


def _waiting_jobs():
    jobs = TransferJob.objects.select_related("source", "target")
    return jobs.filter(status="queued") | jobs.filter(
        status="unpacking", unpack_started_at__isnull=True
    )


def _running_jobs():
    jobs = TransferJob.objects.select_related("source", "target")
    return jobs.filter(status="packing") | jobs.filter(
        status="unpacking", unpack_started_at__isnull=False
    )


def _session_lost(job: TransferJob, server) -> None:
    host = host_only(server.host)
    if job.status == "queued":
        lifecycle.fail(
            job,
            f"the session on {host} expired while waiting in the queue; "
            "submit the transfer again",
            delete=True,
        )
    else:
        lifecycle.wait_for_target_login(
            job,
            f"the session on {host} expired; log in to the target again",
            expect={"unpack_started_at__isnull": True},
        )


# status -> (timestamp the retention period counts from, status afterwards)
_RETENTION = {
    "awaiting_target_login": ("awaiting_login_since", "failed"),
    "awaiting_verification": ("unpack_finished_at", None),
    "failed": ("finished_at", None),
}


def purge_expired(now: datetime) -> list[int]:
    days = settings.TRANSFER_RETENTION_DAYS
    cutoff = now - timedelta(days=days)
    purged = []
    for status, (anchor, new_status) in _RETENTION.items():
        expired = TransferJob.objects.filter(
            status=status,
            archive_deleted_at__isnull=True,
            **{f"{anchor}__lt": cutoff},
        )
        for job in expired:
            try:
                if new_status:
                    message = (
                        f"the archive was deleted after {days} days "
                        "without a target login"
                    )
                    job.move_to(
                        new_status,
                        error_message=message,
                        finished_at=now,
                        archive_deleted_at=now,
                    )
                    job.log(message)
                elif not _claim_archive(job, status, now):
                    continue  # the user acted on it meanwhile
            except InvalidTransition:
                continue  # the user acted on it meanwhile
            delete_workdir(job)
            audit.record("archive_expired", job=job, days=days)
            purged.append(job.pk)
    return purged


REMIND_BEFORE = timedelta(days=1)


def remind_before_purge(now: datetime) -> list[int]:
    """Email once when a waiting job's archive is a day from being deleted."""
    days = settings.TRANSFER_RETENTION_DAYS
    retention = timedelta(days=days)
    reminded = []
    for status, (anchor, _) in _RETENTION.items():
        due = TransferJob.objects.select_related("owner", "source", "target").filter(
            status=status,
            archive_deleted_at__isnull=True,
            reminded_at__isnull=True,
            **{
                f"{anchor}__lt": now - retention + REMIND_BEFORE,
                f"{anchor}__gte": now - retention,
            },
        )
        for job in due:
            if status == "failed" and not job.retryable:
                continue  # nothing the user can do with the archive
            claimed = TransferJob.objects.filter(
                pk=job.pk, status=status, reminded_at__isnull=True
            ).update(reminded_at=now)
            if claimed:
                notify.archive_expires(job, getattr(job, anchor) + retention)
                reminded.append(job.pk)
    return reminded


ORPHAN_LOGIN_AGE = timedelta(minutes=15)


def purge_orphan_logins(now: datetime) -> list[str]:
    """Delete form-check sessions no job took over; returns their names.

    A request that dies between the checks and ``submit_job`` (proxy timeout,
    restart) leaves its ``preflight-*`` folders behind, holding a session key
    or a token. Nothing is logged out: a password session idles out in 10
    minutes, and a token login is never logged out.
    """
    root = Path(settings.TRANSFER_ARCHIVE_ROOT)
    cutoff = (now - ORPHAN_LOGIN_AGE).timestamp()
    removed = []
    for folder in root.glob("preflight-*"):
        try:
            if folder.stat().st_mtime >= cutoff:
                continue
        except FileNotFoundError:
            continue  # taken over by submit_job meanwhile
        shutil.rmtree(folder, ignore_errors=True)
        removed.append(folder.name)
    return removed


def _claim_archive(job: TransferJob, status: str, now: datetime) -> bool:
    """Mark the archive deleted, only if the job is still as it was read.

    retry_unpack expects archive_deleted_at to be empty, so of a retry and
    this, only the first one wins.
    """
    return bool(
        TransferJob.objects.filter(
            pk=job.pk, status=status, archive_deleted_at__isnull=True
        ).update(archive_deleted_at=now)
    )
