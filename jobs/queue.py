"""The one place jobs are put on the queue.

Functions are given as dotted paths ("jobs.tasks.run_pack"), which rq
imports in the worker. RQ's default timeout is 180 s; a pack can take hours.
"""

import uuid

import django_rq
from django.conf import settings
from rq import Worker
from rq.exceptions import NoSuchJobError
from rq.job import Job

QUEUE = "transfers"


def new_job_id() -> str:
    """An rq job id, made before queueing so the job row holds it first."""
    return uuid.uuid4().hex


def enqueue(func, *args, job_id: str) -> str:
    """Queue under ``job_id``, which the caller has already saved on the job.

    Saving it first closes the gap in which a worker could start a job whose
    row still has no (or an old) rq id, and reconcile would fail it.
    """
    job = django_rq.get_queue(QUEUE).enqueue(
        func, *args, job_timeout=settings.TRANSFER_JOB_TIMEOUT_SECONDS, job_id=job_id
    )
    return job.id


def running_job_ids() -> set[str]:
    """Ids of the rq jobs live workers are running right now."""
    workers = Worker.all(queue=django_rq.get_queue(QUEUE))
    return {job_id for w in workers if (job_id := w.get_current_job_id())}


def job_pending(job_id: str) -> bool:
    """Whether rq still holds the job and will run it (or is running it)."""
    if not job_id:
        return False
    try:
        job = Job.fetch(job_id, connection=django_rq.get_connection(QUEUE))
    except NoSuchJobError:
        return False
    return job.get_status() in ("queued", "started", "deferred", "scheduled")
