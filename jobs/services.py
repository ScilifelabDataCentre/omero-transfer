"""Everything a user (through the web pages) can do to a job.

Passwords are only ever local variables here: they go to ``OmeroCli.login``
and are dropped. The session that login creates lives in the job's own
session dir, where the worker (and the scheduler's keepalive) pick it up.
"""

import shutil
from dataclasses import dataclass

from django.db import transaction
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


@dataclass(frozen=True)
class JobSpec:
    source: OmeroServer
    target: OmeroServer
    source_group: str
    target_group: str
    object_spec: str
    merge: bool
    estimated_bytes: int | None = None


def submit_job(owner, spec: JobSpec, source_user: str, source_password: str):
    try:
        object_spec = validate_object(spec.object_spec)
    except InvalidObject as error:
        raise ValueError(str(error)) from error

    with transaction.atomic():
        job = TransferJob.objects.create(
            owner=owner,
            source=spec.source,
            target=spec.target,
            source_group=spec.source_group,
            target_group=spec.target_group,
            source_user_label=user_label(source_user),
            object_spec=object_spec,
            merge=spec.merge,
            estimated_bytes=spec.estimated_bytes,
        )
        _make_workdir(job)
        try:
            spec.source.cli(job.session_dir("source")).login(
                spec.source.host, spec.source_group, source_user, source_password
            )
        except OmeroError:
            delete_workdir(job)
            raise
        audit.record("job_submitted", actor=owner, job=job, object=object_spec)
    job.rq_job_id = queue.enqueue("jobs.tasks.run_pack", job.pk)
    job.save(update_fields=["rq_job_id"])
    return job


def provide_target_login(job: TransferJob, actor, user: str, password: str) -> None:
    _require(job, "awaiting_target_login")
    if not job.archive_path.exists():
        raise ArchiveMissing("the archive is gone; submit the transfer again")
    target_dir = job.session_dir("target")
    target_dir.mkdir(parents=True, exist_ok=True)
    job.target.cli(target_dir).login(job.target.host, job.target_group, user, password)
    job.move_to("unpacking", target_user_label=user_label(user))
    audit.record("target_login", actor=actor, job=job)
    job.rq_job_id = queue.enqueue("jobs.tasks.run_unpack", job.pk)
    job.save(update_fields=["rq_job_id"])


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
    if not job.archive_path.exists():
        raise ArchiveMissing("the archive is gone; submit the transfer again")
    job.move_to(
        "awaiting_target_login",
        error_message="",
        unpack_started_at=None,
        unpack_finished_at=None,
    )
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
        if not session_dir.exists():
            continue
        cli = server.cli(session_dir)
        try:
            cli.resume(server.host)
        except OmeroError:
            continue
        cli.logout()


def delete_workdir(job: TransferJob) -> None:
    shutil.rmtree(job.workdir, ignore_errors=True)


def _make_workdir(job: TransferJob) -> None:
    job.workdir.mkdir(mode=0o700, parents=True)
    job.workdir.chmod(0o700)  # mkdir's mode is reduced by the umask
    job.session_dir("source").mkdir(parents=True)


def _require(job: TransferJob, status: str) -> None:
    if job.status != status:
        raise WrongState(f"the job is {job.status}, not {status}")
