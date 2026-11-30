"""The omero CLI, driven the way common.sh drives it, one session per job.

Each OmeroCli has its own OMERO_SESSIONDIR, so concurrent jobs never share,
reuse or log out each other's sessions (the scripts assume one user running
one transfer at a time).
"""

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from omero_transfer.errors import (
    CredentialsRefused,
    GroupMismatch,
    GroupSwitchFailed,
    LoginFailed,
    group_switch_error,
    is_credential_failure,
)
from omero_transfer.hosts import DEFAULT_PORT, host_only, server_args
from omero_transfer.secrets import user_label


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


Runner = Callable[[Sequence[str], Mapping[str, str]], CommandResult]


def subprocess_runner(args: Sequence[str], env: Mapping[str, str]) -> CommandResult:
    """Run omero with stdin detached, so it can never prompt for a password."""
    completed = subprocess.run(
        list(args),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


class OmeroCli:
    def __init__(
        self,
        session_dir: Path,
        *,
        omero_bin: str = "omero",
        default_port: int = DEFAULT_PORT,
        runner: Runner = subprocess_runner,
    ) -> None:
        self.session_dir = session_dir
        self.omero_bin = omero_bin
        self.default_port = default_port
        self.runner = runner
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
        return self.runner([self.omero_bin, *args], self.env)

    def login(self, host: str, group: str, user: str, password: str) -> None:
        """Log in once and pin the session to ``group`` (common.sh omero_login)."""
        where = host_only(host)
        result = self.run(
            "login",
            "-u",
            user,
            *server_args(host, self.default_port),
            "-g",
            group,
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

        if group.isdigit():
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

    def logout(self) -> None:
        """Log out of a session this instance created; ignore failures."""
        if not self.logged_in:
            return
        self.run("logout")
        self.logged_in = False

    def pack(self, obj: str, archive: Path) -> CommandResult:
        return self.run("transfer", "pack", obj, str(archive))

    def unpack(self, archive: Path, merge: bool) -> CommandResult:
        merge_flag = ["--merge"] if merge else []
        return self.run("transfer", "unpack", *merge_flag, str(archive))
