import os
import sys
import time

import pytest

from omero_transfer.stream import StreamResult, run_streaming

ENV = {"PATH": os.environ["PATH"]}


def never():
    return False


def test_streams_lines_in_order():
    lines = []
    result = run_streaming(
        [sys.executable, "-c", "print('a'); print('b', flush=True)"],
        ENV,
        lines.append,
        never,
        poll_seconds=0.05,
    )

    assert lines == ["a", "b"]
    assert result == StreamResult(0, False)


def test_stderr_is_merged_and_exit_code_kept():
    lines = []
    result = run_streaming(
        [sys.executable, "-c", "import sys; sys.stderr.write('oops\\n'); sys.exit(3)"],
        ENV,
        lines.append,
        never,
        poll_seconds=0.05,
    )

    assert lines == ["oops"]
    assert result == StreamResult(3, False)


def test_stdin_is_detached():
    lines = []
    run_streaming(
        [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"],
        ENV,
        lines.append,
        never,
        poll_seconds=0.05,
    )

    assert lines == ["''"]


def test_stop_kills_process_group(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "print('started', flush=True)\n"
        "time.sleep(60)\n"
    )
    started = time.monotonic()
    stop_at = started + 0.5
    lines = []

    result = run_streaming(
        [sys.executable, "-c", script],
        ENV,
        lines.append,
        lambda: time.monotonic() > stop_at,
        poll_seconds=0.1,
        grace_seconds=1,
    )

    assert result.cancelled is True
    assert time.monotonic() - started < 5
    grandchild = int(pid_file.read_text())
    time.sleep(0.2)
    try:
        os.kill(grandchild, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    assert alive is False


def test_exception_in_should_stop_kills_process_group(tmp_path):
    pid_file = tmp_path / "child.pid"
    script = (
        "import os, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )

    def boom():
        if pid_file.exists():
            raise RuntimeError("db gone")
        return False

    with pytest.raises(RuntimeError):
        run_streaming(
            [sys.executable, "-c", script], ENV, lambda line: None, boom,
            poll_seconds=0.1, grace_seconds=1,
        )  # fmt: skip

    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
