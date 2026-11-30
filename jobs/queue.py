"""The one place jobs are put on the queue.

Functions are given as dotted paths ("jobs.tasks.run_pack"), which rq
imports in the worker. RQ's default timeout is 180 s; a pack can take hours.
"""

import django_rq
from django.conf import settings

QUEUE = "transfers"


def enqueue(func, *args) -> str:
    job = django_rq.get_queue(QUEUE).enqueue(
        func, *args, job_timeout=settings.TRANSFER_JOB_TIMEOUT_SECONDS
    )
    return job.id
