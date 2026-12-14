"""Errors from the omero CLI, classified the way common.sh classifies them."""

# With stdin detached, omero's attempt to ask for another password fails, and
# that attempt only happens when the credentials were refused, never on a DNS
# or connection failure (common.sh credential_failure).
_CREDENTIAL_FAILURE_MARKERS = (
    "cannot request password",
    "incorrect password attempts",
    "Password check failed",
    "Unknown user",
)


class OmeroError(Exception):
    """A failure talking to one OMERO server.

    ``where`` is the bare hostname. ``output`` is omero's raw output, kept out
    of ``str(error)`` because it is only safe to show after masking secrets.
    """

    def __init__(self, message: str, *, where: str, output: str = "") -> None:
        super().__init__(message)
        self.where = where
        self.output = output


class CredentialsRefused(OmeroError):
    """The server refused the username, password or session token."""


class SessionExpired(OmeroError):
    """The job's session is gone (idle timeout, logout or server restart)."""


class LoginFailed(OmeroError):
    """Login failed for a reason other than refused credentials."""


class GroupNotFound(OmeroError):
    """The requested group does not exist on the server."""


class NotGroupMember(OmeroError):
    """The group exists but the user is not a member of it."""


class GroupSwitchFailed(OmeroError):
    """Switching the session to the group failed for another reason."""


class GroupMismatch(OmeroError):
    """The session ended up in a different group from the one requested."""


def is_credential_failure(output: str) -> bool:
    """True when omero refused the credentials rather than failing otherwise."""
    return any(marker in output for marker in _CREDENTIAL_FAILURE_MARKERS)


def group_switch_error(output: str, group: str, where: str) -> OmeroError:
    """The error for a failed `omero sessions group <group>`."""
    if "ApiUsageException" in output:
        return GroupNotFound(
            f"group '{group}' does not exist on {where}", where=where, output=output
        )
    if "SecurityViolation" in output:
        return NotGroupMember(
            f"group '{group}' exists on {where} but you are not a member of it",
            where=where,
            output=output,
        )
    return GroupSwitchFailed(
        f"could not switch to group '{group}' on {where}:\n{output}",
        where=where,
        output=output,
    )
