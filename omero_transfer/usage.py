"""How much storage the objects use, which also proves the user can read them.

`omero fs usage` exits 0 even when it fails; a failure shows only on stderr,
e.g. ``failed: cannot read ome.model.containers.Dataset[999]``. It does not
accept ranges such as ``Image:19-25``, so IDs are listed one by one.
"""

import re

from omero_transfer.cli import OmeroCli
from omero_transfer.errors import OmeroError
from omero_transfer.objects import expand_ids, object_type

_CANNOT_READ = re.compile(r"cannot read ome\.model\.\w+\.(\w+)\[(\d+)\]")


class ObjectNotReadable(OmeroError):
    def __init__(self, message: str, *, object_id: str, where: str = "") -> None:
        super().__init__(message, where=where)
        self.object_id = object_id


def object_usage(cli: OmeroCli, obj: str) -> int:
    ids = ",".join(str(i) for i in expand_ids(obj))
    result = cli.run("fs", "usage", "--size-only", f"{object_type(obj)}:{ids}")
    lines = result.stdout.strip().splitlines()
    if result.returncode == 0 and lines and lines[-1].strip().isdigit():
        return int(lines[-1])
    if match := _CANNOT_READ.search(result.stderr):
        object_id = f"{match.group(1)}:{match.group(2)}"
        raise ObjectNotReadable(
            f"{object_id} does not exist or you cannot read it", object_id=object_id
        )
    raise OmeroError("could not check the objects", where="", output=result.output)
