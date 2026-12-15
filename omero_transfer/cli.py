"""The omero CLI, driven the way common.sh drives it, one session per job.

Each OmeroCli has its own OMERO_SESSIONDIR, so concurrent jobs never share,
reuse or log out each other's sessions (the scripts assume one user running
one transfer at a time).
"""

import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from omero_transfer.errors import (
    CredentialsRefused,
    GroupMismatch,
    GroupSwitchFailed,
    LoginFailed,
    SessionExpired,
    group_switch_error,
    is_credential_failure,
)
from omero_transfer.hosts import DEFAULT_PORT, host_only, server_args
from omero_transfer.secrets import user_label
from omero_transfer.stream import Streamer, StreamResult, run_streaming


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str = ""

    @property
    def output(self) -> str:
        """stdout and stderr together, like the scripts' ``2>&1``.

        Only for classifying failures and for logs. Values read back from
        omero use ``stdout`` alone, as the scripts' ``$(omero ...)`` does:
        omero prints its "Using session ..." banner on stderr.
        """
        return "\n".join(part for part in (self.stdout, self.stderr) if part)


# Called as runner(args, env, timeout=seconds).
Runner = Callable[..., CommandResult]


# Short commands only (login, sessions, obj, hql, logout); pack and unpack
# stream through omero_transfer.stream instead.
COMMAND_TIMEOUT_SECONDS = 120
# Logout ignores the deadline, so a late preflight still ends its session.
LOGOUT_TIMEOUT_SECONDS = 10
TOO_LATE = "omero timed out: the checks took too long"


def subprocess_runner(
    args: Sequence[str],
    env: Mapping[str, str],
    timeout: float = COMMAND_TIMEOUT_SECONDS,
) -> CommandResult:
    """Run omero with stdin detached, so it can never prompt for a password."""
    try:
        completed = subprocess.run(
            list(args),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", f"omero timed out after {timeout:g} s")
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


class OmeroCli:
    def __init__(
        self,
        session_dir: Path,
        *,
        omero_bin: str = "omero",
        default_port: int = DEFAULT_PORT,
        runner: Runner = subprocess_runner,
        streamer: Streamer = run_streaming,
        deadline: float | None = None,
    ) -> None:
        """``deadline`` is a time.monotonic() value after which no command runs."""
        self.session_dir = session_dir
        self.omero_bin = omero_bin
        self.default_port = default_port
        self.runner = runner
        self.streamer = streamer
        self.deadline = deadline
        self.logged_in = False

    @property
    def env(self) -> dict[str, str]:
        return {
            **os.environ,
            "OMERO_SESSIONDIR": str(self.session_dir),
            # The zeroc-ice 3.6.5 sources trigger SyntaxWarnings on Python 3.12.
            "PYTHONWARNINGS": "ignore::SyntaxWarning",
        }

    def run(self, *args: str) -> CommandResult:
        timeout = float(COMMAND_TIMEOUT_SECONDS)
        if self.deadline is not None:
            timeout = min(timeout, self.deadline - time.monotonic())
            if timeout <= 0:
                return CommandResult(124, "", TOO_LATE)
        return self._run(args, timeout)

    def _run(self, args: Sequence[str], timeout: float) -> CommandResult:
        return self.runner([self.omero_bin, *args], self.env, timeout=timeout)

    def login(self, host: str, group: str, user: str, password: str) -> None:
        """Log in once, then switch to ``group`` and check it (common.sh omero_login).

        Unlike common.sh this does not pass -g: with -g OMERO refuses a
        missing group or a non-member as a plain login failure, while
        ``select_group`` can tell those apart (Jira: show which is wrong).
        """
        where = host_only(host)
        result = self.run(
            "login",
            "-u",
            user,
            *server_args(host, self.default_port),
            "-w",
            password,
        )
        if result.returncode != 0:
            if is_credential_failure(result.output):
                raise CredentialsRefused(
                    f"{where} refused the login for {user_label(user)}",
                    where=where,
                    output=result.output,
                )
            raise LoginFailed(
                f"could not log in to {where}", where=where, output=result.output
            )
        self.logged_in = True
        self.select_group(host, group)

    def select_group(self, host: str, group: str) -> None:
        """Switch to ``group``, then read it back (common.sh select_group).

        OMERO falls back to the default group when -g cannot be honoured and
        ignores -g for a session key, so the group is set and checked here.
        """
        where = host_only(host)
        result = self.run("sessions", "group", group)
        if result.returncode != 0:
            raise group_switch_error(result.output, group, where)

        result = self.run("sessions", "group")
        if result.returncode != 0:
            raise GroupSwitchFailed(
                f"could not read the active group on {where}",
                where=where,
                output=result.output,
            )
        group_id = result.stdout.strip().removeprefix("ExperimenterGroup:")

        if group.isascii() and group.isdigit():
            actual = group_id
        else:
            result = self.run("obj", "get", f"ExperimenterGroup:{group_id}", "name")
            if result.returncode != 0:
                raise GroupSwitchFailed(
                    f"could not read the name of group {group_id} on {where}",
                    where=where,
                    output=result.output,
                )
            actual = result.stdout.strip()

        if actual != group:
            raise GroupMismatch(
                f"asked for group '{group}' on {where} "
                f"but the session is in '{actual}'",
                where=where,
            )

    def is_alive(self) -> bool:
        """Whether the session still works; touching it also resets its idle timer."""
        return self.run("sessions", "group").returncode == 0

    def resume(self, host: str) -> None:
        """Take over a session that was created earlier in this session dir."""
        if not self.is_alive():
            where = host_only(host)
            raise SessionExpired(f"the session on {where} has expired", where=where)
        self.logged_in = True

    def logout(self) -> None:
        """Log out of a session this instance created or resumed; never raises."""
        if not self.logged_in:
            return
        try:
            self._run(["logout"], LOGOUT_TIMEOUT_SECONDS)
        except OSError:
            pass
        finally:
            self.logged_in = False

    def pack(
        self,
        obj: str,
        archive: Path,
        *,
        on_line: Callable[[str], None],
        should_stop: Callable[[], bool],
    ) -> StreamResult:
        return self._stream(
            ["transfer", "pack", obj, str(archive)], on_line, should_stop
        )

    def unpack(
        self,
        archive: Path,
        merge: bool,
        *,
        on_line: Callable[[str], None],
        should_stop: Callable[[], bool],
    ) -> StreamResult:
        merge_flag = ["--merge"] if merge else []
        return self._stream(
            ["transfer", "unpack", *merge_flag, str(archive)], on_line, should_stop
        )

    def _stream(
        self,
        args: list[str],
        on_line: Callable[[str], None],
        should_stop: Callable[[], bool],
    ) -> StreamResult:
        return self.streamer([self.omero_bin, *args], self.env, on_line, should_stop)
