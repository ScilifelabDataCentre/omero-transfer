"""Run the bash functions in scripts/common.sh and compare with the port.

The expected values in the other service tests were derived by hand from the
bash; these tests ask bash itself, so the two can never drift apart.
"""

import subprocess
from pathlib import Path

import pytest

from omero_transfer.errors import is_credential_failure
from omero_transfer.hosts import host_only, host_port, server_args
from omero_transfer.objects import InvalidObject, validate_object
from omero_transfer.secrets import user_label

COMMON_SH = Path(__file__).resolve().parents[2] / "scripts" / "common.sh"

HOSTS = [
    "omero.example.org",
    "omero.example.org:4064",
    "omero.example.org:4100",
    "ssl://omero.example.org",
    "ssl://omero.example.org:4064",
    "ssl://omero.example.org:4100",
    "tcp://omero.example.org",
    "ws://omero.example.org",
    "wss://omero.example.org",
    "wss://omero.example.org/omero-ws",
    "wss://h:443/omero-ws",
    "ssl://h/x:4100",
    "tcp://h:",
    "h:abc",
    "SSL://h",
    "a://b://c:5",
    "localhost",
]

OBJECTS = [
    "Image:19",
    "Dataset:1,4,7",
    "Image:19-25",
    "Image:1-3,7,9-10",
    "Project:3",
    "Plate:2",
    "Screen:5",
    "dataset:1",
    "Image:",
    "Image:a",
    "Image:1-",
    "Image:1,,2",
    "Image 1",
    "Well:1",
    "Image:1-2-3",
    "Image:01",
]

OUTPUTS = [
    "stdin is not a terminal: cannot request password",
    "3 incorrect password attempts",
    "Password check failed",
    "Unknown user alice",
    "Ice.ConnectionRefusedException: localhost:4999 isn't running",
    "Ice.DNSException",
    "",
]

USERS = [
    "alice",
    "3f2b9c1e-8a4d-4e6f-9b2a-1c3d5e7f9a0b",
    "3F2B9C1E-8A4D-4E6F-9B2A-1C3D5E7F9A0B",
    "short-id",
]


def bash(snippet: str, *args: str, port: str = "4064") -> subprocess.CompletedProcess:
    """Source common.sh and run ``snippet`` with ``args`` as "$@"."""
    return subprocess.run(
        ["bash", "-c", f'source "{COMMON_SH}"; PORT={port}; {snippet}', "bash", *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("host", HOSTS)
def test_host_only_matches_bash(host):
    assert host_only(host) == bash('host_only "$1"', host).stdout


@pytest.mark.parametrize("port", ["4064", "4063"])
@pytest.mark.parametrize("host", HOSTS)
def test_host_port_matches_bash(host, port):
    assert (
        str(host_port(host, default_port=int(port)))
        == bash('host_port "$1"', host, port=port).stdout
    )


@pytest.mark.parametrize("host", HOSTS)
def test_server_args_matches_conn_flags(host):
    result = bash('conn_flags "$1"; printf "%s\\n" "${CONN_FLAGS[@]}"', host)

    assert server_args(host) == result.stdout.splitlines()


@pytest.mark.parametrize("obj", OBJECTS)
def test_object_validation_matches_validate_config(obj):
    result = bash(
        "SRC=a DST=b SRC_USER=u SRC_GROUP=g DST_USER=u DST_GROUP=g ARCHIVE=x "
        'MERGE=false OBJ="$1"; validate_config',
        obj,
    )
    try:
        validate_object(obj)
        python_accepts = True
    except InvalidObject:
        python_accepts = False

    assert python_accepts == (result.returncode == 0), result.stderr


@pytest.mark.parametrize("output", OUTPUTS)
def test_credential_failure_matches_bash(output):
    assert is_credential_failure(output) == (
        bash('credential_failure "$1"', output).returncode == 0
    )


@pytest.mark.parametrize("user", USERS)
def test_user_label_matches_bash(user):
    assert user_label(user) == bash('user_label "$1"', user).stdout
