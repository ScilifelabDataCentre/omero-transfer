"""The allowlist of OMERO servers, transfer jobs, their logs and the audit log.

No password or session token is ever stored here: logins happen in
``OmeroCli`` and only the session in the job's own session dir survives.
"""

from pathlib import Path
from typing import Literal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from omero_transfer.cli import OmeroCli
from omero_transfer.containers import web_link
from omero_transfer.hosts import host_only, host_port
from omero_transfer.objects import InvalidObject, validate_object
from omero_transfer.secrets import TOKEN_LABEL, mask

_SCHEMES = ("ssl", "tcp", "ws", "wss")


def validate_host(value: str) -> None:
    if not value or any(ch.isspace() for ch in value):
        raise ValidationError("Enter a host name without spaces.")
    if "://" in value and value.split("://", 1)[0] not in _SCHEMES:
        raise ValidationError(f"The prefix must be one of: {', '.join(_SCHEMES)}.")
    if not host_only(value):
        raise ValidationError("Enter a host name.")


def validate_object_spec(value: str) -> None:
    try:
        validate_object(value)
    except InvalidObject as error:
        raise ValidationError(str(error)) from error


class OmeroServer(models.Model):
    """One entry of the allowlist; only admins add or change these."""

    name = models.CharField(max_length=100, unique=True)
    host = models.CharField(
        max_length=255,
        validators=[validate_host],
        help_text="Host name, or with a prefix such as ssl://omero.example.org",
    )
    port = models.PositiveIntegerField(
        default=4064, help_text="Used only when the host has no prefix."
    )
    web_url = models.URLField(verbose_name="OMERO.web URL")
    enabled = models.BooleanField(default=True)
    receives_data = models.BooleanField(
        "Ours (receives data)",
        default=False,
        help_text="Ticked: users can transfer into this server only. "
        "Not ticked: users can transfer from this server only.",
    )

    def __str__(self) -> str:
        return self.name

    @property
    def effective_port(self) -> int:
        return host_port(self.host, self.port)

    def cli(self, session_dir: Path, *, deadline: float | None = None) -> OmeroCli:
        return OmeroCli(session_dir, default_port=self.port, deadline=deadline)


class InvalidTransition(Exception):
    pass


Side = Literal["source", "target"]

# Running, or waiting for the user; a failed job the user can still retry
# counts too (see _RETRYABLE).
ONGOING = (
    "queued",
    "packing",
    "awaiting_target_login",
    "unpacking",
    "awaiting_verification",
)
NEEDS_YOU = ("awaiting_target_login", "awaiting_verification")
# Statuses whose archive the retention cleanup deletes after a while.
RETAINED = ("awaiting_target_login", "awaiting_verification", "failed")
_RETRYABLE = models.Q(
    status="failed", pack_finished_at__isnull=False, archive_deleted_at__isnull=True
)
_ONGOING = models.Q(status__in=ONGOING) | _RETRYABLE
_NEEDS_YOU = models.Q(status__in=NEEDS_YOU) | _RETRYABLE

_NEXT_STEP = {
    "queued": "Waiting to start",
    "packing": "Packing",
    "awaiting_target_login": "Log in to the target",
    "unpacking": "Unpacking",
    "awaiting_verification": "Check the result",
    "completed": "Done",
    "failed": "Failed",
    "cancelled": "Cancelled",
}


class TransferJobQuerySet(models.QuerySet):
    def ongoing(self):
        """Running or waiting for the user; those waiting for the user first."""
        return self.filter(_ONGOING).order_by(
            models.Case(
                models.When(_NEEDS_YOU, then=0),
                default=1,
                output_field=models.IntegerField(),
            ),
            "-created_at",
            "-pk",
        )

    def finished(self):
        return self.exclude(_ONGOING)

    def needing_user(self):
        return self.filter(_NEEDS_YOU)

    def queue_positions(self) -> dict[int, int]:
        """For each queued job, how many queued jobs are ahead of it."""
        queued = self.filter(status="queued").order_by("created_at", "pk")
        return {
            pk: ahead for ahead, pk in enumerate(queued.values_list("pk", flat=True))
        }

    def counts(self) -> dict[str, int]:
        return self.aggregate(
            ongoing=models.Count("pk", filter=_ONGOING),
            needs_you=models.Count("pk", filter=_NEEDS_YOU),
        )


class TransferJob(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued"
        PACKING = "packing"
        AWAITING_TARGET_LOGIN = "awaiting_target_login"
        UNPACKING = "unpacking"
        AWAITING_VERIFICATION = "awaiting_verification"
        COMPLETED = "completed"
        FAILED = "failed"
        CANCELLED = "cancelled"

    TRANSITIONS = {
        "queued": {"packing", "failed", "cancelled"},
        "packing": {"awaiting_target_login", "failed", "cancelled"},
        "awaiting_target_login": {"unpacking", "failed", "cancelled"},
        # Back to awaiting_target_login when the target session expired
        # before the unpack started.
        "unpacking": {
            "awaiting_verification",
            "awaiting_target_login",
            "failed",
            "cancelled",
        },
        "awaiting_verification": {"completed"},
        "failed": {"awaiting_target_login"},
        "completed": set(),
        "cancelled": set(),
    }

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    source = models.ForeignKey(OmeroServer, on_delete=models.PROTECT, related_name="+")
    target = models.ForeignKey(OmeroServer, on_delete=models.PROTECT, related_name="+")
    source_group = models.CharField(max_length=255)
    target_group = models.CharField(max_length=255)
    # user_label() values only: a session token is never stored.
    source_user_label = models.CharField(max_length=255)
    target_user_label = models.CharField(max_length=255, blank=True)
    object_spec = models.CharField(max_length=1000, validators=[validate_object_spec])
    merge = models.BooleanField(default=False)

    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.QUEUED
    )
    cancel_requested = models.BooleanField(default=False)
    error_message = models.TextField(blank=True)
    rq_job_id = models.CharField(max_length=64, blank=True)
    # From the new-transfer form; a resubmitted form finds its job by it.
    submission_id = models.UUIDField(null=True, blank=True, unique=True, editable=False)

    estimated_bytes = models.BigIntegerField(null=True, blank=True)
    archive_size_bytes = models.BigIntegerField(null=True, blank=True)
    archive_md5 = models.CharField(max_length=32, blank=True)
    new_container_type = models.CharField(max_length=16, blank=True)
    new_container_id = models.BigIntegerField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    pack_started_at = models.DateTimeField(null=True, blank=True)
    pack_finished_at = models.DateTimeField(null=True, blank=True)
    unpack_started_at = models.DateTimeField(null=True, blank=True)
    unpack_finished_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    archive_deleted_at = models.DateTimeField(null=True, blank=True)
    # Set on every entry to awaiting_target_login; retention counts from it.
    awaiting_login_since = models.DateTimeField(null=True, blank=True)
    # When the owner was told the archive will soon be deleted; cleared on
    # every entry to a status retention counts from, so each wait gets one.
    reminded_at = models.DateTimeField(null=True, blank=True)

    objects = TransferJobQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"#{self.pk} {self.object_spec} ({self.status})"

    @property
    def retryable(self) -> bool:
        """A failed unpack whose archive the retention cleanup has not deleted."""
        return (
            self.status == "failed"
            and self.pack_finished_at is not None
            and self.archive_deleted_at is None
        )

    @property
    def phase(self) -> str:
        """running, needs_you, done, failed or cancelled; for badges."""
        if self.status in NEEDS_YOU or self.retryable:
            return "needs_you"
        if self.status in ONGOING:
            return "running"
        return {"completed": "done"}.get(self.status, self.status)

    @property
    def next_step(self) -> str:
        if self.retryable:
            return "Retry possible"
        ahead = getattr(self, "ahead", None)  # set by the views for queued jobs
        if self.status == "queued" and ahead is not None:
            return f"Waiting to start ({ahead} ahead)" if ahead else "Starting soon"
        return _NEXT_STEP[self.status]

    def queue_ahead(self) -> int:
        """How many queued jobs, anyone's, the workers take before this one."""
        earlier = models.Q(created_at__lt=self.created_at) | models.Q(
            created_at=self.created_at, pk__lt=self.pk
        )
        return TransferJob.objects.filter(earlier, status="queued").count()

    def pack_progress(self) -> dict | None:
        """How far the pack has got; None when not packing.

        omero transfer pack downloads into ``archive.zip_folder``, then zips
        it into the archive, and prints nothing per image: the bytes on disk
        against the estimate are the best measure there is.
        """
        if self.status != "packing":
            return None
        if self.archive_path.exists():
            return {"zipping": True}
        done = 0
        folder = self.archive_path.with_name(self.archive_path.name + "_folder")
        for path in folder.rglob("*"):
            try:
                if path.is_file():
                    done += path.stat().st_size
            except FileNotFoundError:
                continue  # moved or deleted while counting
        return {"done": done, "total": self.estimated_bytes}

    @property
    def workdir(self) -> Path:
        return Path(settings.TRANSFER_ARCHIVE_ROOT) / f"job-{self.pk}"

    @property
    def archive_path(self) -> Path:
        return self.workdir / "archive.zip"

    def session_dir(self, side: Side) -> Path:
        return self.workdir / "sessions" / side

    def move_to(self, status: str, *, expect: dict | None = None, **fields) -> None:
        """Change the status, only if nobody changed it since this was loaded.

        The web process and the worker both move jobs; the conditional update
        makes a cancel and a worker start never overwrite each other.
        """
        if status not in self.TRANSITIONS[self.status]:
            raise InvalidTransition(f"job {self.pk}: {self.status} -> {status}")
        if self.status in ("packing", "unpacking"):
            fields.setdefault("cancel_requested", False)  # the run is over
        if status == "awaiting_target_login":
            fields.setdefault("awaiting_login_since", timezone.now())
        if status in RETAINED:
            fields.setdefault("reminded_at", None)
        updated = TransferJob.objects.filter(
            pk=self.pk, status=self.status, **(expect or {})
        ).update(status=status, **fields)
        if not updated:
            raise InvalidTransition(f"job {self.pk} is no longer {self.status}")
        self.refresh_from_db(fields=["status", *fields])

    def keeps_session_open(self, side: str) -> bool:
        """True for an SSO token login, which is never logged out.

        Logging it out ends every session joined with the same token: the
        user's other jobs and their OMERO.web session.
        """
        return getattr(self, f"{side}_user_label") == TOKEN_LABEL

    def log(self, text: str) -> None:
        JobLogLine.objects.create(job=self, text=mask(text))

    def log_many(self, lines: list[str]) -> None:
        JobLogLine.objects.bulk_create(
            JobLogLine(job=self, text=mask(line)) for line in lines
        )

    @property
    def new_container_url(self) -> str | None:
        if not self.new_container_type or self.new_container_id is None:
            return None
        return web_link(
            self.target.web_url, self.new_container_type, self.new_container_id
        )


class JobLogLine(models.Model):
    job = models.ForeignKey(TransferJob, on_delete=models.CASCADE, related_name="lines")
    at = models.DateTimeField(auto_now_add=True)
    text = models.TextField()

    class Meta:
        ordering = ["id"]


class AuditEvent(models.Model):
    class Action(models.TextChoices):
        JOB_SUBMITTED = "job_submitted"
        JOB_CANCELLED = "job_cancelled"
        TARGET_LOGIN = "target_login"
        UNPACK_RETRIED = "unpack_retried"
        RESULT_CONFIRMED = "result_confirmed"
        ARCHIVE_DELETED = "archive_deleted"
        ARCHIVE_EXPIRED = "archive_expired"
        JOB_FAILED = "job_failed"

    at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    job = models.ForeignKey(
        TransferJob, null=True, blank=True, on_delete=models.SET_NULL
    )
    action = models.CharField(max_length=32, choices=Action.choices)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-at"]
