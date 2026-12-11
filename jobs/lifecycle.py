"""The status changes that come with side effects, in one place.

The web process (services), the worker (tasks) and the scheduler
(maintenance) all move jobs. Whatever has to happen with a move (log line,
audit event, logout, deleting the folder, telling the user) happens here, so
every path does the same.
"""

import shutil

from django.utils import timezone

from jobs import audit, notify, queue
from jobs.models import InvalidTransition, TransferJob
from omero_transfer.errors import OmeroError


def fail(
    job: TransferJob,
    reason: str,
    *,
    expect: dict | None = None,
    logout: bool = False,
    delete: bool = False,
    actor=None,
) -> None:
    """Fail the job and tell its owner; raises InvalidTransition like move_to."""
    job.move_to(
        "failed", expect=expect, error_message=reason, finished_at=timezone.now()
    )
    job.log(reason)
    audit.record("job_failed", actor=actor, job=job, reason=reason)
    if logout:
        logout_sessions(job)
    if delete:
        delete_workdir(job)
    notify.job_failed(job)


def wait_for_target_login(
    job: TransferJob, reason: str, *, expect: dict | None = None
) -> None:
    """Send the job back to the target login, and tell its owner."""
    job.move_to("awaiting_target_login", expect=expect)
    job.log(reason)
    notify.needs_target_login(job)


def cancel(job: TransferJob, *, note: str = "", expect: dict | None = None) -> None:
    """Cancel, log out and delete everything; raises InvalidTransition."""
    job.move_to("cancelled", expect=expect, finished_at=timezone.now())
    if note:
        job.log(note)
    logout_sessions(job)
    delete_workdir(job)


def queue_unpack(job: TransferJob, *, actor=None, reused: bool = False) -> None:
    """Audit and queue an unpack the job was already moved to."""
    if reused:
        audit.record("target_login", actor=actor, job=job, reused=True)
    else:
        audit.record("target_login", actor=actor, job=job)
    queue.enqueue("jobs.tasks.run_unpack", job.pk, job_id=job.rq_job_id)


def unpack_with_kept_login(job: TransferJob) -> bool:
    """Start the unpack with the target login from the form, if the job kept it.

    The worker's resume finds out whether that session is still open; if it
    is not, the job goes back to waiting for a target login.
    """
    if job.status != "awaiting_target_login" or not job.session_dir("target").exists():
        return False
    try:
        job.move_to("unpacking", rq_job_id=queue.new_job_id())
    except InvalidTransition:
        return False  # cancelled, or the user logged in meanwhile
    job.log(f"unpacking with the login to {job.target} from the form")
    queue_unpack(job, reused=True)
    return True


def logout_sessions(job: TransferJob) -> None:
    """Log out whatever sessions the job still holds; failures are ignored."""
    for side, server in (("source", job.source), ("target", job.target)):
        session_dir = job.session_dir(side)
        if not session_dir.exists() or job.keeps_session_open(side):
            continue
        cli = server.cli(session_dir)
        try:
            cli.resume(server.host)
        except OmeroError:
            continue
        cli.logout()


def delete_workdir(job: TransferJob) -> None:
    shutil.rmtree(job.workdir, ignore_errors=True)
