"""Host and port handling, ported from host_only, host_port and conn_flags.

Plain string operations on purpose: urllib.parse reads a scheme-less
"host:4064" differently from the bash parameter expansions in common.sh.
"""

import re
import socket

DEFAULT_PORT = 4064

# Port omero itself derives from each scheme (common.sh host_port).
_SCHEME_PORTS = {"ssl": 4064, "tcp": 4063, "ws": 80, "wss": 443}
_TRAILING_PORT = re.compile(r":([0-9]+)$")


def host_only(host: str) -> str:
    """Bare hostname: drop any scheme://, any /path and any :port."""
    bare = host.split("://", 1)[1] if "://" in host else host
    bare = bare.split("/", 1)[0]
    return bare.rsplit(":", 1)[0] if ":" in bare else bare


def host_port(host: str, default_port: int = DEFAULT_PORT) -> int:
    """Port a host string implies: explicit :port, then scheme, then default."""
    match = _TRAILING_PORT.search(host)
    if match:
        return int(match.group(1))
    scheme = host.split("://", 1)[0] if "://" in host else host
    return _SCHEME_PORTS.get(scheme, default_port)


def server_args(host: str, default_port: int = DEFAULT_PORT) -> list[str]:
    """The -s/-p arguments for omero login.

    omero reads a trailing :port itself and fails with "Port specified twice"
    if -p is also given, and derives the port from a URL scheme, so -p is only
    added for a plain hostname.
    """
    args = ["-s", host]
    if "://" not in host and not _TRAILING_PORT.search(host):
        args += ["-p", str(default_port)]
    return args


def is_reachable(
    host: str, default_port: int = DEFAULT_PORT, timeout: float = 5.0
) -> bool:
    """Whether the OMERO port accepts a connection (check.sh: nc -z -w 5)."""
    try:
        with socket.create_connection(
            (host_only(host), host_port(host, default_port)), timeout
        ):
            return True
    except OSError:
        return False
