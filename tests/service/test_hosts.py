import pytest

from omero_transfer.hosts import DEFAULT_PORT, host_only, host_port, server_args


def test_default_port_is_4064():
    assert DEFAULT_PORT == 4064


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("omero.example.org", "omero.example.org"),
        ("ssl://omero.example.org", "omero.example.org"),
        ("ssl://omero.example.org:4064", "omero.example.org"),
        ("omero.example.org:4064", "omero.example.org"),
        ("wss://omero.example.org/omero-ws", "omero.example.org"),
    ],
)
def test_host_only_strips_scheme_path_and_port(host, expected):
    assert host_only(host) == expected


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("omero.example.org:4100", 4100),
        ("ssl://h", 4064),
        ("tcp://h", 4063),
        ("ws://h", 80),
        ("wss://h", 443),
        ("h", 4064),
        ("ssl://h:4100", 4100),
    ],
)
def test_host_port_follows_the_script(host, expected):
    assert host_port(host) == expected


def test_host_port_uses_the_given_default_for_a_plain_host():
    assert host_port("h", default_port=4063) == 4063


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("h", ["-s", "h", "-p", "4064"]),
        ("ssl://h", ["-s", "ssl://h"]),
        ("h:4064", ["-s", "h:4064"]),
        ("ssl://h:4064", ["-s", "ssl://h:4064"]),
    ],
)
def test_server_args_adds_port_only_for_a_plain_host(host, expected):
    assert server_args(host) == expected
