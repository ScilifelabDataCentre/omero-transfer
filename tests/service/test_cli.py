import os
from pathlib import Path

import pytest

from omero_transfer.cli import (
    COMMAND_TIMEOUT_SECONDS,
    LOGOUT_TIMEOUT_SECONDS,
    TOO_LATE,
    CommandResult,
    OmeroCli,
    subprocess_runner,
)
from omero_transfer.errors import (
    CredentialsRefused,
    GroupMismatch,
    GroupSwitchFailed,
    LoginFailed,
    NotGroupMember,
    SessionExpired,
)
from omero_transfer.stream import StreamResult

TOKEN = "3f2b9c1e-8a4d-4e6f-9b2a-1c3d5e7f9a0b"


class FakeRunner:
    """Returns canned results in order and records every call."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.timeouts = []

    def __call__(self, args, env, timeout=None):
        self.calls.append((list(args), dict(env)))
        self.timeouts.append(timeout)
        return self.results.pop(0)


def ok(stdout="", stderr=""):
    return CommandResult(returncode=0, stdout=stdout, stderr=stderr)


def fail(stderr):
    return CommandResult(returncode=1, stdout="", stderr=stderr)


def make_cli(tmp_path, runner, name="job"):
    return OmeroCli(tmp_path / name, runner=runner)


def test_env_isolates_sessions(tmp_path):
    first = make_cli(tmp_path, FakeRunner(), "job-1")
    second = make_cli(tmp_path, FakeRunner(), "job-2")

    assert first.env["OMERO_SESSIONDIR"] == str(tmp_path / "job-1")
    assert second.env["OMERO_SESSIONDIR"] == str(tmp_path / "job-2")
    assert first.env["PYTHONWARNINGS"] == "ignore::SyntaxWarning"


def test_login_args_have_no_group(tmp_path):
    # Without -g OMERO accepts the login and `sessions group` then says
    # whether the group is missing or the user is not a member (R41).
    runner = FakeRunner(ok(), ok(), ok("ExperimenterGroup:5"), ok("lab"))
    make_cli(tmp_path, runner).login("h", "lab", "alice", "pw")

    assert runner.calls[0][0] == [
        "omero", "login", "-u", "alice", "-s", "h", "-p", "4064", "-w", "pw",
    ]  # fmt: skip
    assert runner.calls[1][0][1:] == ["sessions", "group", "lab"]


def test_login_credentials_refused_hides_token_and_password(tmp_path):
    runner = FakeRunner(fail("... Password check failed ..."))

    with pytest.raises(CredentialsRefused) as excinfo:
        make_cli(tmp_path, runner).login("ssl://h", "lab", TOKEN, TOKEN)

    message = str(excinfo.value)
    assert message == "h refused the login for (session token)"
    assert TOKEN not in message


def test_login_other_failure_hides_password(tmp_path):
    runner = FakeRunner(fail("Ice.ConnectionRefusedException"))

    with pytest.raises(LoginFailed) as excinfo:
        make_cli(tmp_path, runner).login("h", "lab", "alice", "pw-secret")

    assert str(excinfo.value) == "could not log in to h"
    assert "pw-secret" not in str(excinfo.value)
    assert excinfo.value.output == "Ice.ConnectionRefusedException"


def test_select_group_by_name_ok(tmp_path):
    runner = FakeRunner(
        ok("switched to group 5"), ok("ExperimenterGroup:5\n"), ok("lab\n")
    )
    make_cli(tmp_path, runner).select_group("h", "lab")

    assert [call[0][1:] for call in runner.calls] == [
        ["sessions", "group", "lab"],
        ["sessions", "group"],
        ["obj", "get", "ExperimenterGroup:5", "name"],
    ]


def test_select_group_by_id_ok(tmp_path):
    runner = FakeRunner(ok(), ok("ExperimenterGroup:5"))
    make_cli(tmp_path, runner).select_group("h", "5")

    assert len(runner.calls) == 2


def test_select_group_mismatch(tmp_path):
    runner = FakeRunner(ok(), ok("ExperimenterGroup:5"), ok("other"))

    with pytest.raises(GroupMismatch) as excinfo:
        make_cli(tmp_path, runner).select_group("ssl://h:4064", "lab")

    assert str(excinfo.value) == (
        "asked for group 'lab' on h but the session is in 'other'"
    )


def test_select_group_not_member(tmp_path):
    runner = FakeRunner(fail("omero.SecurityViolation"))

    with pytest.raises(NotGroupMember):
        make_cli(tmp_path, runner).select_group("h", "lab")


def test_logout_only_when_logged_in(tmp_path):
    runner = FakeRunner()
    make_cli(tmp_path, runner).logout()

    assert runner.calls == []


def test_logout_after_login(tmp_path):
    runner = FakeRunner(ok(), ok(), ok("ExperimenterGroup:5"), ok("lab"), ok())
    cli = make_cli(tmp_path, runner)
    cli.login("h", "lab", "alice", "pw")
    cli.logout()

    assert runner.calls[-1][0] == ["omero", "logout"]


def test_pack_and_unpack_args(tmp_path):
    calls = []

    def streamer(args, env, on_line, should_stop):
        calls.append(list(args))
        assert env["OMERO_SESSIONDIR"] == str(tmp_path / "job")
        return StreamResult(0, False)

    cli = OmeroCli(tmp_path / "job", runner=FakeRunner(), streamer=streamer)
    archive = Path("/a/x.zip")
    hooks = {"on_line": print, "should_stop": lambda: False}

    assert cli.pack("Dataset:1", archive, **hooks) == StreamResult(0, False)
    cli.unpack(archive, merge=True, **hooks)
    cli.unpack(archive, merge=False, **hooks)

    assert calls == [
        ["omero", "transfer", "pack", "Dataset:1", "/a/x.zip"],
        ["omero", "transfer", "unpack", "--merge", "/a/x.zip"],
        ["omero", "transfer", "unpack", "/a/x.zip"],
    ]


def test_select_group_readback_failure(tmp_path):
    runner = FakeRunner(ok(), fail("boom"))

    with pytest.raises(GroupSwitchFailed) as excinfo:
        make_cli(tmp_path, runner).select_group("h", "lab")

    assert str(excinfo.value) == "could not read the active group on h"


def test_select_group_name_lookup_failure(tmp_path):
    runner = FakeRunner(ok(), ok("ExperimenterGroup:5"), fail("boom"))

    with pytest.raises(GroupSwitchFailed) as excinfo:
        make_cli(tmp_path, runner).select_group("h", "lab")

    assert str(excinfo.value) == "could not read the name of group 5 on h"


def test_select_group_reads_back_from_stdout_only(tmp_path):
    banner = "Using session for alice@h:4064. Idle timeout: 10 min. Current group: lab"
    runner = FakeRunner(
        ok(stderr=banner),
        ok(stdout="ExperimenterGroup:5\n", stderr=banner),
        ok(stdout="lab\n", stderr=banner),
    )
    make_cli(tmp_path, runner).select_group("h", "lab")

    assert runner.calls[2][0][1:] == ["obj", "get", "ExperimenterGroup:5", "name"]


def test_output_combines_stdout_and_stderr():
    result = CommandResult(returncode=1, stdout="out", stderr="err")

    assert result.output == "out\nerr"


def test_runner_timeout_returns_124():
    result = subprocess_runner(
        ["sleep", "5"], {"PATH": os.environ["PATH"]}, timeout=0.1
    )

    assert result.returncode == 124
    assert "timed out" in result.stderr


def test_logout_swallows_runner_error(tmp_path):
    def broken(args, env, timeout=None):
        raise OSError("omero vanished")

    cli = make_cli(tmp_path, broken)
    cli.logged_in = True
    cli.logout()

    assert cli.logged_in is False


def test_resume_raises_session_expired(tmp_path):
    cli = make_cli(tmp_path, FakeRunner(fail("no session")))

    with pytest.raises(SessionExpired) as caught:
        cli.resume("ssl://omero.example.org")

    assert caught.value.where == "omero.example.org"
    assert cli.logged_in is False


def test_resume_marks_logged_in_so_logout_runs(tmp_path):
    runner = FakeRunner(ok("ExperimenterGroup:5"), ok())
    cli = make_cli(tmp_path, runner)

    cli.resume("h")
    cli.logout()

    assert [call[0][1:] for call in runner.calls] == [
        ["sessions", "group"],
        ["logout"],
    ]


def test_is_alive(tmp_path):
    assert make_cli(tmp_path, FakeRunner(ok())).is_alive() is True
    assert make_cli(tmp_path, FakeRunner(fail("x"))).is_alive() is False


def test_commands_get_the_default_timeout_without_deadline(tmp_path):
    runner = FakeRunner(ok())
    make_cli(tmp_path, runner).run("sessions", "group")

    assert runner.timeouts == [COMMAND_TIMEOUT_SECONDS]


def test_commands_get_only_the_time_left_before_the_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr("omero_transfer.cli.time.monotonic", lambda: 1000.0)
    runner = FakeRunner(ok())
    cli = OmeroCli(tmp_path / "job", runner=runner, deadline=1030.0)

    cli.run("sessions", "group")

    assert runner.timeouts == [30.0]


def test_no_command_runs_after_the_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr("omero_transfer.cli.time.monotonic", lambda: 1000.0)
    runner = FakeRunner()
    cli = OmeroCli(tmp_path / "job", runner=runner, deadline=999.0)

    result = cli.run("sessions", "group")

    assert result.returncode == 124
    assert result.stderr == TOO_LATE
    assert runner.calls == []


def test_logout_runs_after_the_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr("omero_transfer.cli.time.monotonic", lambda: 1000.0)
    runner = FakeRunner(ok())
    cli = OmeroCli(tmp_path / "job", runner=runner, deadline=999.0)
    cli.logged_in = True

    cli.logout()

    assert runner.calls[0][0] == ["omero", "logout"]
    assert runner.timeouts == [LOGOUT_TIMEOUT_SECONDS]


def test_select_group_treats_non_ascii_digits_as_name(tmp_path):
    runner = FakeRunner(ok(), ok("ExperimenterGroup:5"), ok("\u0661\u0662"))
    make_cli(tmp_path, runner).select_group("h", "\u0661\u0662")

    assert runner.calls[2][0][1:] == ["obj", "get", "ExperimenterGroup:5", "name"]
