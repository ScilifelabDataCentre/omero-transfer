"""Run a long omero command (pack, unpack), passing on each output line.

The command gets its own process group, so cancelling also stops the Java
importer and anything else it started.
"""

import os
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class StreamResult:
    returncode: int
    cancelled: bool


Streamer = Callable[..., StreamResult]


def run_streaming(
    args: Sequence[str],
    env: Mapping[str, str],
    on_line: Callable[[str], None],
    should_stop: Callable[[], bool],
    *,
    poll_seconds: float = 1.0,
    grace_seconds: float = 10.0,
) -> StreamResult:
    process = subprocess.Popen(
        list(args),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )

    def read() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            on_line(line.rstrip("\n"))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()

    cancelled = False
    try:
        while True:
            try:
                returncode = process.wait(timeout=poll_seconds)
                break
            except subprocess.TimeoutExpired:
                pass
            if should_stop():
                cancelled = True
                returncode = _stop(process, grace_seconds)
                break
    except BaseException:
        # e.g. rq's job timeout or a database error in should_stop:
        # never leave omero running behind a job marked failed.
        _stop(process, grace_seconds)
        raise

    if cancelled:
        # The process group is gone; don't wait on a pipe a stray child holds.
        reader.join(timeout=grace_seconds)
    else:
        reader.join()
    return StreamResult(returncode, cancelled)


def _stop(process: subprocess.Popen, grace_seconds: float) -> int:
    _signal_group(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        pass
    # Children may outlive the leader, so the group always gets SIGKILL.
    _signal_group(process.pid, signal.SIGKILL)
    return process.wait()


def _signal_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass
