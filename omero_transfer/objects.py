"""Validation of the object string, ported from validate_config in common.sh."""

import re

OBJECT_TYPES = ("Image", "Dataset", "Project", "Plate", "Screen")

# Same pattern as common.sh validate_config. Case-sensitive on purpose.
_OBJECT_PATTERN = re.compile(
    r"^(Image|Dataset|Project|Plate|Screen):[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$"
)


class InvalidObject(ValueError):
    """The object string is not something omero transfer pack accepts."""


def validate_object(value: str) -> str:
    """Return the object string without surrounding whitespace, or raise."""
    stripped = value.strip()
    if not _OBJECT_PATTERN.fullmatch(stripped):
        raise InvalidObject(
            "OBJ must look like Image:19, Dataset:1,4,7 or Image:19-25 "
            f"(got '{stripped}')"
        )
    return stripped


def object_type(value: str) -> str:
    """Return the type before the colon, e.g. "Plate" for "Plate:2"."""
    return value.split(":", 1)[0]


def expand_ids(value: str) -> list[int]:
    """The IDs an object string names: ``Image:19-21,30`` -> [19, 20, 21, 30]."""
    ids: list[int] = []
    for part in validate_object(value).split(":", 1)[1].split(","):
        first, _, last = part.partition("-")
        ids.extend(range(int(first), int(last or first) + 1))
    return ids
