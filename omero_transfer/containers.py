"""Find what unpack created, so the user gets a link to it.

unpack prints no IDs. It does tag every image it imports with a map
annotation ``md5=<md5 of the archive>`` (omero-cli-transfer's default
``--metadata all``), so the newest image with that tag leads to the
new container. Queries run in the session's current group only.
"""

import hashlib
import re
from pathlib import Path

from omero_transfer.cli import OmeroCli

_MD5 = re.compile(r"[0-9a-f]{32}")
_CHUNK = 1024 * 1024

_IMAGE_BY_MD5 = (
    "select max(i.id) from Image i join i.annotationLinks l join l.child a "
    "join a.mapValue mv where mv.name = 'md5' and mv.value = '{md5}'"
)
_LINK_PARENT = "select max(l.parent.id) from {link} l where l.child.id = {{id}}"
_PARENT = {
    "Dataset": _LINK_PARENT.format(link="DatasetImageLink"),
    "Project": _LINK_PARENT.format(link="ProjectDatasetLink"),
    "Plate": (
        "select max(w.plate.id) from Well w join w.wellSamples ws "
        "where ws.image.id = {id}"
    ),
    "Screen": _LINK_PARENT.format(link="ScreenPlateLink"),
}
# Each type is reached from the image through these steps.
_PATH = {
    "Image": [],
    "Dataset": ["Dataset"],
    "Project": ["Dataset", "Project"],
    "Plate": ["Plate"],
    "Screen": ["Plate", "Screen"],
}


def archive_md5(path: Path) -> str:
    """The md5 unpack stores on each image it imports."""
    digest = hashlib.md5()
    with path.open("rb") as archive:
        while chunk := archive.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def find_new_container(
    cli: OmeroCli, object_type: str, md5: str
) -> tuple[str, int] | None:
    if not _MD5.fullmatch(md5):
        raise ValueError(f"not an md5 hex digest: {md5!r}")
    found = _query_id(cli, _IMAGE_BY_MD5.format(md5=md5))
    for step in _PATH[object_type]:
        if found is None:
            return None
        found = _query_id(cli, _PARENT[step].format(id=found))
    return None if found is None else (object_type, found)


def web_link(web_url: str, object_type: str, object_id: int) -> str:
    return f"{web_url.rstrip('/')}/webclient/?show={object_type.lower()}-{object_id}"


def _query_id(cli: OmeroCli, query: str) -> int | None:
    """The single value of ``query``, or None.

    ``--style csv`` prints a ``#,Col1`` header, then ``0,<value>``; an empty
    ``max()`` prints just ``0``.
    """
    result = cli.run("hql", "-q", "--style", "csv", "--limit", "1", query)
    if result.returncode != 0:
        return None
    rows = [line for line in result.stdout.splitlines() if line.strip()]
    if len(rows) < 2:
        return None
    columns = rows[-1].split(",")
    if len(columns) < 2 or not columns[1].strip().isdigit():
        return None
    return int(columns[1])
