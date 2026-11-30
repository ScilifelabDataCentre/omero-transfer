"""Guards on repository configuration that no other test exercises."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_compose_publishes_ports_on_localhost_only():
    # The local OMERO has root/omero and the web app runs with DEBUG on.
    compose = (ROOT / "compose.yaml").read_text()
    published = re.findall(r'^\s*-\s*"([^"]+:\d+)"\s*$', compose, re.MULTILINE)

    assert published
    assert all(port.startswith("127.0.0.1:") for port in published), published


def test_ci_installs_exactly_what_the_lockfile_pins():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()

    assert "uv sync --locked" in ci


def test_ci_actions_are_pinned_to_commit_shas():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    actions = re.findall(r"uses:\s*(\S+)", ci)

    assert actions
    assert all(re.search(r"@[0-9a-f]{40}$", action) for action in actions), actions


def test_dockerignore_keeps_env_files_out_of_the_image():
    ignored = (ROOT / ".dockerignore").read_text().splitlines()

    assert ".env" in ignored
    assert "*.env" in ignored
