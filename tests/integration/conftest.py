"""Fixtures for tests against the local OMERO from compose.

Start it first:  docker compose --profile omero up -d
Run with:        uv run --group web --group dev pytest -m integration -q
Or, with Java (needed by unpack), inside Compose:
                 docker compose --profile omero run --rm --build test
"""

import os

import pytest

from omero_transfer.cli import OmeroCli

HOST = os.environ.get("OMERO_TEST_HOST", "localhost")
ROOT_PASSWORD = "omero"  # throwaway default from compose.yaml


@pytest.fixture(scope="session")
def omero_users(tmp_path_factory):
    """Groups src-lab and dst-lab; alice is in both, bob only in src-lab."""
    root = OmeroCli(tmp_path_factory.mktemp("root-session"))
    root.login(HOST, "system", "root", ROOT_PASSWORD)
    try:
        for group in ("src-lab", "dst-lab"):
            _check(root.run("group", "add", "--ignore-existing", group))
        _check(
            root.run(
                "user", "add", "--ignore-existing", "alice", "Alice", "Test",
                "--group-name", "src-lab", "dst-lab", "-P", "alice-pw",
            )
        )  # fmt: skip
        _check(
            root.run(
                "user", "add", "--ignore-existing", "bob", "Bob", "Test",
                "--group-name", "src-lab", "-P", "bob-pw",
            )
        )  # fmt: skip
    finally:
        root.logout()
    return {"alice": "alice-pw", "bob": "bob-pw"}


@pytest.fixture
def cli(tmp_path):
    session = OmeroCli(tmp_path / "session")
    yield session
    session.logout()


def _check(result):
    assert result.returncode == 0, result.output
