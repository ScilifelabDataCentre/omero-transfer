"""The checks run when a user submits a transfer (Jira user flow, step 3).

Each failure is keyed by the form field it belongs to, so the page can show
it next to that field. Passwords are only ever arguments here: both sessions
that the checks create are handed to ``submit_job``. The target one is a
token login; the unpack reuses it if it is still open after the pack.
"""

import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from django.conf import settings
from django.db.models import Sum
from django.db.models.functions import Coalesce, Greatest
from django.views.decorators.debug import sensitive_variables

from jobs.formatting import human_size
from jobs.models import TransferJob
from omero_transfer.errors import (
    CredentialsRefused,
    GroupMismatch,
    GroupNotFound,
    GroupSwitchFailed,
    NotGroupMember,
    OmeroError,
)
from omero_transfer.hosts import host_only, is_reachable
from omero_transfer.objects import object_type
from omero_transfer.secrets import mask
from omero_transfer.usage import ObjectNotReadable, object_usage

Kind = Literal["password", "token"]
_GROUP_ERRORS = (GroupNotFound, NotGroupMember, GroupMismatch, GroupSwitchFailed)


@dataclass(frozen=True, repr=False)
class Credentials:
    user: str
    password: str = field(repr=False)
    kind: Kind = "password"

    def __repr__(self) -> str:
        # Error reports print locals with repr(); for a token login the
        # user is the token itself.
        user = "(session token)" if self.kind == "token" else self.user
        return f"Credentials(user={user!r}, kind={self.kind!r})"


def credentials(kind: Kind, user: str, password: str, token: str) -> Credentials:
    """An SSO session token is passed as both username and password (C15)."""
    if kind == "token":
        return Credentials(token, token, "token")
    return Credentials(user, password)


class PreflightFailed(Exception):
    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(errors.values()))
        self.errors = errors


@dataclass(frozen=True)
class Checked:
    source_session: Path
    target_session: Path
    estimated_bytes: int
    warnings: list[str]
    notes: list[str]


def field_errors(side: str, error: OmeroError, creds: Credentials) -> dict[str, str]:
    """The form field an OMERO login or group error belongs to, and its message."""
    if isinstance(error, CredentialsRefused):
        name = "token" if creds.kind == "token" else "user"
    elif isinstance(error, _GROUP_ERRORS):
        name = "group"
    else:
        name = "server"
    message = mask(str(error).splitlines()[0], [creds.password])
    return {f"{side}_{name}": message}


def _too_late(deadline: float) -> PreflightFailed | None:
    if time.monotonic() < deadline:
        return None
    seconds = settings.TRANSFER_PREFLIGHT_SECONDS
    return PreflightFailed(
        {
            "__all__": f"The checks took longer than {seconds} s. Try again, "
            "or transfer fewer objects at a time."
        }
    )


@sensitive_variables("source", "target")
def preflight(spec, source: Credentials, target: Credentials) -> Checked:
    """Check both servers, logins, groups, objects and space, within a deadline.

    The deadline keeps the request under the proxy's read timeout: a request
    the proxy gave up on would still create the job.
    """
    deadline = time.monotonic() + settings.TRANSFER_PREFLIGHT_SECONDS
    sides = (
        ("source", spec.source, spec.source_group, source),
        ("target", spec.target, spec.target_group, target),
    )
    errors: dict[str, str] = {}
    for side, server, _, _ in sides:
        if not is_reachable(server.host, server.port):
            errors[f"{side}_server"] = (
                f"{host_only(server.host)}:{server.effective_port} is not reachable. "
                "Check the hostname and that the server is reachable from your network."
            )
    if errors:
        raise PreflightFailed(errors)

    root = Path(settings.TRANSFER_ARCHIVE_ROOT)
    clis = {}
    for side, server, _, _ in sides:
        session = root / f"preflight-{uuid.uuid4().hex}"
        session.mkdir(mode=0o700)
        clis[side] = server.cli(session, deadline=deadline)

    passed = False
    try:
        for side, server, group, creds in sides:
            try:
                clis[side].login(server.host, group, creds.user, creds.password)
            except OmeroError as error:
                errors.update(field_errors(side, error, creds))
        if errors:
            raise _too_late(deadline) or PreflightFailed(errors)

        try:
            estimate = object_usage(clis["source"], spec.object_spec)
        except ObjectNotReadable as error:
            raise PreflightFailed({"object_spec": str(error)}) from error
        except OmeroError as error:
            failed = PreflightFailed({"object_spec": mask(str(error))})
            raise _too_late(deadline) or failed from error

        # pack writes the files, zips them, then deletes the files: ~2x at peak.
        # A layout repair then holds the zip, its files and the new zip: ~3x.
        needed = 3 * estimate
        free = shutil.disk_usage(root).free - reserved_bytes()
        if needed > free:
            raise PreflightFailed(
                {
                    "__all__": "Not enough space for this transfer: needs about "
                    f"{human_size(needed)}, {human_size(max(free, 0))} free."
                }
            )

        warnings = []
        if object_type(spec.object_spec) in ("Plate", "Screen"):
            warnings.append(
                "Plates and Screens need omero.policy.binary_access relaxed on "
                f"{host_only(spec.source.host)}, or pack will fail"
            )
        notes = [
            f"estimated archive size: {human_size(estimate)}; "
            f"free space on the archive volume: {human_size(max(free, 0))}",
            *warnings,
        ]
        passed = True
        return Checked(
            clis["source"].session_dir,
            clis["target"].session_dir,
            estimate,
            warnings,
            notes,
        )
    finally:
        if not passed:
            discard_login(clis["target"], target)
            discard_login(clis["source"], source)


def reserved_bytes() -> int:
    """Space other jobs will still take on the archive volume.

    Not yet packed: ~3x the estimate (a layout repair holds the zip, its
    files and the new zip). Packed but not yet unpacked: unpack extracts the
    zip next to it; reserve the larger of the source estimate and the zip,
    since a zip can be much smaller than its files.
    """
    jobs = TransferJob.objects
    to_pack = jobs.filter(status__in=("queued", "packing")).aggregate(
        total=Sum("estimated_bytes")
    )["total"]
    to_unpack = jobs.filter(
        status__in=("awaiting_target_login", "unpacking"),
        unpack_finished_at__isnull=True,
    ).aggregate(
        total=Sum(
            Greatest(Coalesce("estimated_bytes", 0), Coalesce("archive_size_bytes", 0))
        )
    )["total"]
    return 3 * (to_pack or 0) + (to_unpack or 0)


def discard_login(cli, creds: Credentials) -> None:
    """Log out (unless it is a token login) and delete the session dir."""
    # Logging out a token login would also end the user's OMERO.web session,
    # and every job that uses the same token.
    if creds.kind != "token":
        cli.logout()
    shutil.rmtree(cli.session_dir, ignore_errors=True)
