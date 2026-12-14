"""Whether the parts the web app cannot see for itself are working.

`/healthz` only says the web process answers. The scheduler (`manage.py
maintain`) keeps sessions alive and the workers run the transfers; if either
stops, jobs wait silently, so `manage.py health` and the admin's storage page
check them.
"""

import time

import django_rq
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from rq import Worker

from jobs.queue import QUEUE

HEARTBEAT_KEY = "maintain-heartbeat"


def beat() -> None:
    """Called by the scheduler every round."""
    cache.set(HEARTBEAT_KEY, time.time(), timeout=None)


def heartbeat_age() -> float | None:
    """Seconds since the scheduler's last round; None if it never ran."""
    at = cache.get(HEARTBEAT_KEY)
    return None if at is None else time.time() - at


def worker_count() -> int:
    return len(Worker.all(queue=django_rq.get_queue(QUEUE)))


def problems() -> list[str]:
    """What is wrong, in words; empty when everything works."""
    found = []
    try:
        connection.ensure_connection()
    except Exception as error:
        found.append(f"database unreachable: {error}")
    try:
        django_rq.get_connection(QUEUE).ping()
    except Exception as error:
        found.append(f"redis unreachable: {error}")
        return found  # the checks below need Redis
    age = heartbeat_age()
    limit = 3 * settings.TRANSFER_KEEPALIVE_SECONDS
    if age is None:
        found.append("the scheduler (manage.py maintain) has not run")
    elif age > limit:
        found.append(
            f"the scheduler's last round was {age:.0f} s ago (limit {limit} s)"
        )
    if worker_count() == 0:
        found.append(f"no worker is listening on the {QUEUE} queue")
    return found
