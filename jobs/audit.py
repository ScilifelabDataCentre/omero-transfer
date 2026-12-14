"""The audit log: who did what to which job, never with a secret in it."""

from jobs.models import AuditEvent
from omero_transfer.secrets import mask


def record(action: str, *, actor=None, job=None, **detail) -> AuditEvent:
    return AuditEvent.objects.create(
        action=action,
        actor=actor,
        job=job,
        detail={key: mask(str(value)) for key, value in detail.items()},
    )
