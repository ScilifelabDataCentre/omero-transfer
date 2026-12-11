"""Everything a user (through the web pages) can do to a job.

Passwords are only ever local variables here: they go to ``OmeroCli.login``
and are dropped. The session that login creates lives in the job's own
session dir, where the worker (and the scheduler's keepalive) pick it up.
"""

import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from django.db import IntegrityError, transaction
from django.utils import timezone

from jobs import audit, queue
from jobs.models import InvalidTransition, OmeroServer, TransferJob
from omero_transfer.errors import OmeroError
from omero_transfer.objects import InvalidObject, validate_object
from omero_transfer.secrets import user_label


class WrongState(Exception):
    pass


class ArchiveMissing(Exception):
    pass


class AlreadySubmitted(Exception):
    """A request with the same form submission created ``job`` first."""

    def __init__(self, job: TransferJob) -> None:
        super().__init__(f"the form was already submitted as job {job.pk}")
        self.job = job


@dataclass(frozen=True)
class JobSpec:
    source: OmeroServer
    target: OmeroServer
    source_group: str
    target_group: str
    object_spec: str
    merge: bool
    estimated_bytes: int | None = None


def submit_job(
    owner,
    spec: JobSpec,
    source_user_label: str,
    source_session: Path,
    *,
    target_session: Path | None = None,
    target_user_label: str = "",
    notes: list[str] | tuple[str, ...] = (),
    submission_id: uuid.UUID | None = None,
):
    """Queue a job whose preflight passed; the sessions are its live logins.

    ``target_session`` is kept for the unpack, which uses it if it is still
    open then. Raises AlreadySubmitted, and leaves both sessions to the
    caller, when another request already created a job for ``submission_id``.
    """
    try:
        object_spec = validate_object(spec.object_spec)
    except InvalidObject as error:
        raise ValueError(str(error)) from error

    try:
        with transaction.atomic():
            job = TransferJob.objects.create(
                owner=owner,
                source=spec.source,
                target=spec.target,
                source_group=spec.source_group,
                target_group=spec.target_group,
                source_user_label=source_user_label,
                # Also what keeps a kept token login from being logged out.
                target_user_label=target_user_label if target_session else "",
                object_spec=object_spec,
                merge=spec.merge,
                estimated_bytes=spec.estimated_bytes,
                rq_job_id=queue.new_job_id(),  # saved before the job is queued
                submission_id=submission_id,
            )
    except IntegrityError:
        if submission_id is None:
            raise
        existing = TransferJob.objects.filter(submission_id=submission_id).first()
        if existing is None:
            raise
        raise AlreadySubmitted(existing) from None
    job.workdir.mkdir(mode=0o700, parents=True)
    job.workdir.chmod(0o700)  # mkdir's mode is reduced by the umask
    job.session_dir("source").parent.mkdir()
    Path(source_session).rename(job.session_dir("source"))
    if target_session is not None:
        Path(target_session).rename(job.session_dir("target"))
    job.log_many(list(notes))
    audit.record("job_submitted", actor=owner, job=job, object=object_spec)
    queue.enqueue("jobs.tasks.run_pack", job.pk, job_id=job.rq_job_id)
    return job


def provide_target_login(job: TransferJob, actor, creds) -> None:
    """Log in to the target before unpack (C6); ``creds`` is a preflight.Credentials."""
    _require(job, "awaiting_target_login")
    if not job.archive_path.exists():
        raise ArchiveMissing("the archive is gone; submit the transfer again")
    target_dir = job.session_dir("target")
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    # Each request logs in in its own folder, so two submits at once never
    # touch each other's session; the one that claims the job moves it into
    # place, as submit_job does for the source.
    login_dir = Path(tempfile.mkdtemp(dir=target_dir.parent, prefix="target-login-"))
    cli = job.target.cli(login_dir)

    def discard_login():
        # A token login is not logged out: that would end its OMERO.web session.
        if creds.kind != "token":
            cli.logout()
        shutil.rmtree(login_dir, ignore_errors=True)

    try:
        cli.login(job.target.host, job.target_group, creds.user, creds.password)
    except OmeroError:
        discard_login()  # a half-done login (e.g. wrong group) is not reused
        raise
    try:
        job.move_to(
            "unpacking",
            target_user_label=user_label(creds.user),
            rq_job_id=queue.new_job_id(),  # not the pack's; saved before queueing
        )
    except InvalidTransition:
        discard_login()  # another submit won, or the job was cancelled
        raise WrongState("the job is no longer waiting for a target login") from None
    shutil.rmtree(target_dir, ignore_errors=True)  # left by an earlier attempt
    try:
        login_dir.rename(target_dir)
    except FileNotFoundError:
        # Cancelled right after the claim: the cancel deleted the job folder.
        discard_login()
        raise WrongState("the job was cancelled") from None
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
    audit.record("target_login", job=job, reused=True)
    queue.enqueue("jobs.tasks.run_unpack", job.pk, job_id=job.rq_job_id)
    return True


def cancel_job(job: TransferJob, actor) -> None:
    for _ in range(2):  # once more if the worker moved the job meanwhile
        if _cancel_now(job) or _ask_worker_to_cancel(job):
            audit.record("job_cancelled", actor=actor, job=job)
            return
        job.refresh_from_db()
    raise WrongState(f"a {job.status} job cannot be cancelled")


def _cancel_now(job: TransferJob) -> bool:
    """Cancel a job no worker is running: waiting, or an unpack not yet started."""
    waiting = job.status in ("queued", "awaiting_target_login") or (
        job.status == "unpacking" and job.unpack_started_at is None
    )
    if not waiting:
        return False
    try:
        job.move_to(
            "cancelled",
            expect={"unpack_started_at__isnull": True},
            finished_at=timezone.now(),
        )
    except InvalidTransition:
        return False
    logout_sessions(job)
    delete_workdir(job)
    return True


def _ask_worker_to_cancel(job: TransferJob) -> bool:
    """The worker stops the running omero and finishes the cancel."""
    return bool(
        TransferJob.objects.filter(
            pk=job.pk, status__in=("packing", "unpacking")
        ).update(cancel_requested=True)
    )


def retry_unpack(job: TransferJob, actor) -> None:
    _require(job, "failed")
    if job.pack_finished_at is None:
        raise WrongState("the pack did not finish; submit the transfer again")
    gone = ArchiveMissing("the archive is gone; submit the transfer again")
    if job.archive_deleted_at is not None or not job.archive_path.exists():
        raise gone
    try:
        job.move_to(
            "awaiting_target_login",
            # Retention cleanup claims the archive the same way: first one wins.
            expect={"archive_deleted_at__isnull": True},
            error_message="",
            unpack_started_at=None,
            unpack_finished_at=None,
        )
    except InvalidTransition:
        job.refresh_from_db(fields=["status", "archive_deleted_at"])
        if job.archive_deleted_at is not None:
            raise gone from None
        raise WrongState(f"the job is {job.status}, not failed") from None
    job.log(
        "Retrying unpack with the existing archive. Objects created by the "
        "failed attempt are not removed."
    )
    audit.record("unpack_retried", actor=actor, job=job)


def confirm_result(job: TransferJob, actor) -> None:
    _require(job, "awaiting_verification")
    now = timezone.now()
    already_deleted = job.archive_deleted_at is not None
    job.move_to(
        "completed", finished_at=now, archive_deleted_at=job.archive_deleted_at or now
    )
    delete_workdir(job)
    audit.record("result_confirmed", actor=actor, job=job)
    if not already_deleted:
        audit.record("archive_deleted", actor=actor, job=job)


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


def _require(job: TransferJob, status: str) -> None:
    if job.status != status:
        raise WrongState(f"the job is {job.status}, not {status}")
