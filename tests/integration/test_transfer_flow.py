"""A real pack and unpack between two groups of the local OMERO.

unpack runs the Java importer, so run these inside Compose:
    docker compose --profile omero run --rm --build test
"""

import shutil
import time

import pytest

from omero_transfer.containers import archive_md5, find_new_container
from omero_transfer.stream import run_streaming

from .conftest import HOST

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("java") is None, reason="unpack needs Java"),
]


def _ok(result):
    assert result.returncode == 0, result.output
    return result.stdout.strip()


@pytest.fixture
def source_dataset(cli, omero_users, tmp_path):
    """A dataset with one fake 32x32 image in src-lab, owned by alice."""
    cli.login(HOST, "src-lab", "alice", omero_users["alice"])
    dataset = _ok(cli.run("obj", "new", "Dataset", "name=nor821-flow"))
    fake = tmp_path / "img&sizeX=32&sizeY=32.fake"
    fake.touch()
    _ok(cli.run("import", "-d", dataset.split(":")[1], str(fake)))
    return int(dataset.split(":")[1])


def test_dataset_round_trip(cli, source_dataset, omero_users, tmp_path):
    archive = tmp_path / "archive.zip"
    lines = []
    hooks = {"on_line": lines.append, "should_stop": lambda: False}

    packed = cli.pack(f"Dataset:{source_dataset}", archive, **hooks)
    assert packed.returncode == 0, "\n".join(lines)
    assert archive.exists()
    cli.logout()

    cli.login(HOST, "dst-lab", "alice", omero_users["alice"])
    unpacked = cli.unpack(archive, merge=False, **hooks)
    assert unpacked.returncode == 0, "\n".join(lines[-40:])

    found = find_new_container(cli, "Dataset", archive_md5(archive))
    assert found is not None
    assert found[0] == "Dataset"
    assert found[1] != source_dataset


def test_cancel_stops_a_real_pack(cli, source_dataset, tmp_path):
    started = time.monotonic()
    result = run_streaming(
        [cli.omero_bin, "transfer", "pack", f"Dataset:{source_dataset}",
         str(tmp_path / "a.zip")],
        cli.env,
        lambda line: None,
        lambda: time.monotonic() - started > 1,
        poll_seconds=0.2,
    )  # fmt: skip

    assert result.cancelled is True


def test_keepalive_extends_session(cli, omero_users):
    cli.login(HOST, "src-lab", "alice", omero_users["alice"])
    _ok(cli.run("sessions", "timeout", "60"))

    time.sleep(45)
    assert cli.is_alive() is True
    time.sleep(45)  # 90 s after login, 45 s after the last touch

    assert cli.is_alive() is True
