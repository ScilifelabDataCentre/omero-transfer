"""Emails to a job's owner when the job needs them.

Sent by whichever process moved the job, usually the worker or the scheduler,
so links are built from TRANSFER_SITE_URL. A mail that cannot be sent is
logged and dropped: a mail server outage must never break a transfer. No
token or password is ever in a job, so none can be in a mail; the body is
masked anyway, like the log.
"""

import logging
from datetime import datetime

from django.conf import settings
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.urls import get_script_prefix, reverse

from omero_transfer.secrets import mask

log = logging.getLogger(__name__)

_SUBJECTS = {
    "target_login": "Transfer #{pk}: log in to {target} to unpack",
    "verification": "Transfer #{pk}: check the result",
    "failed": "Transfer #{pk} failed",
    "expiring": "Transfer #{pk}: the archive will be deleted soon",
}


def needs_target_login(job) -> bool:
    return _send(job, "target_login")


def needs_verification(job) -> bool:
    return _send(job, "verification")


def job_failed(job) -> bool:
    return _send(job, "failed")


def archive_expires(job, at: datetime) -> bool:
    return _send(job, "expiring", deleted_at=at)


def _send(job, kind: str, **context) -> bool:
    if not settings.TRANSFER_NOTIFY:
        return False
    to = job.owner.email
    if not to:
        return False
    # TRANSFER_SITE_URL already ends with the script prefix that reverse() adds.
    path = reverse("job_detail", args=[job.pk]).removeprefix(get_script_prefix())
    url = f"{settings.TRANSFER_SITE_URL.rstrip('/')}/{path}"
    subject = _SUBJECTS[kind].format(pk=job.pk, target=job.target)
    body = render_to_string(
        f"jobs/email/{kind}.txt", {"job": job, "url": url, **context}
    )
    try:
        send_mail(mask(subject), mask(body), None, [to])
    except Exception:
        log.exception("could not email the owner of job %s (%s)", job.pk, kind)
        return False
    return True
