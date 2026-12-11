"""The two background jobs, run by `manage.py rqworker transfers`.

Each takes over the session the web process created in the job's session
dir (no password reaches the worker), streams omero's output into the job
log, stops omero when the user cancels, and always logs out.
"""

import shutil
import subprocess
import sys
import time

from django.conf import settings
from django.utils import timezone
from rq import get_current_job

from jobs import audit
from jobs.models import InvalidTransition, TransferJob
from jobs.services import delete_workdir, logout_sessions, unpack_with_kept_login
from omero_transfer.containers import archive_md5, find_new_container
from omero_transfer.errors import SessionExpired
from omero_transfer.objects import object_type

FLUSH_SECONDS = 2
FLUSH_LINES = 100
CANCEL_CHECK_SECONDS = 2


def _current_rq_id() -> str | None:
    """The id of the rq job running this task; None when called directly."""
    current = get_current_job()
    return current.id if current else None


def _mine() -> dict:
    """Claim condition: the job is still queued under this rq job's id.

    A job sent back to the target login keeps its old rq job in the queue;
    after a new login it is queued again under a new id, and only that one
    may run it, or reconcile would fail the live transfer.
    """
    rq_id = _current_rq_id()
    return {} if rq_id is None else {"rq_job_id": rq_id}


def _is_stale(job: TransferJob) -> bool:
    rq_id = _current_rq_id()
    return rq_id is not None and rq_id != job.rq_job_id


def run_pack(job_id: int) -> None:
    job = TransferJob.objects.select_related("source").get(pk=job_id)
    if job.status != "queued" or _is_stale(job):
        return
    root = settings.TRANSFER_ARCHIVE_ROOT
    if job.estimated_bytes and shutil.disk_usage(root).free < job.estimated_bytes:
        _fail(job, "not enough free space on the archive volume")
        return

    cli = job.source.cli(job.session_dir("source"))
    try:
        cli.resume(job.source.host)
    except SessionExpired as error:
        _fail(job, f"{error}; submit the transfer again")
        return

    try:
        job.move_to("packing", expect=_mine(), pack_started_at=timezone.now())
    except InvalidTransition:
        return  # cancelled meanwhile, or another worker took it
    result = _stream(job, cli, "pack", lambda hooks: cli.pack(
        job.object_spec, job.archive_path, **hooks
    ))  # fmt: skip
    if result is None:
        return
    if result.returncode != 0 or not job.archive_path.exists():
        reason = (
            f"pack failed (exit {result.returncode}); see the log"
            if result.returncode != 0
            else "pack finished but wrote no archive; see the log"
        )
        _fail(job, reason)
        delete_workdir(job)  # a partial archive is of no use to anyone
        return
    # Before the md5: a repair rewrites the archive, and unpack stores its md5.
    if not repair_archive(job):
        # The archive is kept for a maintainer to look at; retention deletes it.
        _fail(job, "the archive cannot be unpacked as it is; see the log")
        logout_sessions(job)
        shutil.rmtree(job.workdir / "sessions", ignore_errors=True)
        return

    size = job.archive_path.stat().st_size
    job.log(f"archive size: {human_size(size)}")
    try:
        job.move_to(
            "awaiting_target_login",
            # A cancel asked for during the repair or the md5 wins.
            expect={"cancel_requested": False},
            pack_finished_at=timezone.now(),
            archive_size_bytes=size,
            archive_md5=archive_md5(job.archive_path),
        )
    except InvalidTransition:
        job.refresh_from_db(fields=["status", "cancel_requested"])
        if job.status != "packing" or not job.cancel_requested:
            raise
        job.move_to("cancelled", finished_at=timezone.now())
        job.log("pack cancelled")
        logout_sessions(job)
        delete_workdir(job)
        return
    unpack_with_kept_login(job)


def run_unpack(job_id: int) -> None:
    job = TransferJob.objects.select_related("target").get(pk=job_id)
    if job.status != "unpacking" or job.unpack_started_at is not None:
        return
    if _is_stale(job):
        return
    if not job.archive_path.exists():
        _fail(job, "the archive is gone; submit the transfer again")
        return

    cli = job.target.cli(job.session_dir("target"))
    try:
        cli.resume(job.target.host)
    except SessionExpired as error:
        job.move_to("awaiting_target_login")
        job.log(f"{error}; log in to the target again")
        return

    started = TransferJob.objects.filter(
        pk=job.pk, status="unpacking", unpack_started_at__isnull=True, **_mine()
    ).update(unpack_started_at=timezone.now())
    if not started:
        if not job.keeps_session_open("target"):
            cli.logout()
        return  # cancelled, sent back to login, or another worker took it
    found = None

    def unpack(hooks):
        nonlocal found
        result = cli.unpack(job.archive_path, job.merge, **hooks)
        if result.returncode == 0 and not result.cancelled:
            # Still logged in to the target, in the target group.
            md5 = job.archive_md5 or archive_md5(job.archive_path)
            found = find_new_container(cli, object_type(job.object_spec), md5)
        return result

    result = _stream(job, cli, "unpack", unpack)
    if result is None:
        return
    if result.returncode != 0:
        _fail(job, f"unpack failed (exit {result.returncode}); see the log")
        return

    if found is None:
        job.log("could not find the new container; look for it in OMERO.web")
    job.move_to(
        "awaiting_verification",
        unpack_finished_at=timezone.now(),
        new_container_type=found[0] if found else "",
        new_container_id=found[1] if found else None,
    )


def repair_archive(job: TransferJob) -> bool:
    """Run the scripts' layout repair (unpack.sh does the same); True if usable.

    omero-cli-transfer 1.3.2 can pack a file under a repeated folder, where
    unpack cannot find it. scripts/fix_archive.py rewrites the archive only
    when that happened.
    """
    job.log("checking the archive folder layout")
    script = settings.BASE_DIR / "scripts" / "fix_archive.py"
    result = subprocess.run(
        [sys.executable, str(script), str(job.archive_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    job.log_many(result.stdout.splitlines())
    return result.returncode == 0


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


def _stream(job, cli, stage, run):
    """Run ``run(hooks)``; finish the job here if it was cancelled or crashed.

    Returns the StreamResult when the caller should go on, else None.
    """
    log = _LogBuffer(job)

    def should_stop() -> bool:
        log.flush_if_due()
        return log.cancel_requested()

    try:
        result = run({"on_line": log.add, "should_stop": should_stop})
    except Exception:
        log.flush()
        _fail(job, f"{stage} stopped unexpectedly; see the log")
        raise
    finally:
        if not job.keeps_session_open("source" if stage == "pack" else "target"):
            cli.logout()
        log.flush()

    if result.cancelled:
        job.move_to("cancelled", finished_at=timezone.now())
        job.log(f"{stage} cancelled")
        logout_sessions(job)
        delete_workdir(job)
        return None
    return result


class _LogBuffer:
    """Collects lines from the reader thread; the main thread writes them.

    Django DB connections are per thread, so only the main thread (inside
    should_stop and at the end) touches the database.
    """

    def __init__(self, job: TransferJob) -> None:
        self.job = job
        self.lines: list[str] = []
        self.last_flush = time.monotonic()
        self.last_check = float("-inf")
        self.cancelled = False

    def add(self, line: str) -> None:
        self.lines.append(line)

    def flush_if_due(self) -> None:
        due = time.monotonic() - self.last_flush >= FLUSH_SECONDS
        if due or len(self.lines) >= FLUSH_LINES:
            self.flush()

    def flush(self) -> None:
        lines, self.lines = self.lines, []
        if lines:
            self.job.log_many(lines)
        self.last_flush = time.monotonic()

    def cancel_requested(self) -> bool:
        if time.monotonic() - self.last_check >= CANCEL_CHECK_SECONDS:
            self.last_check = time.monotonic()
            self.cancelled = TransferJob.objects.filter(
                pk=self.job.pk, cancel_requested=True
            ).exists()
        return self.cancelled


def _fail(job: TransferJob, message: str) -> None:
    job.refresh_from_db(fields=["status"])
    job.move_to("failed", error_message=message, finished_at=timezone.now())
    job.log(message)
    audit.record("job_failed", job=job, reason=message)
