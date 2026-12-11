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


MAX_IDS = 10_000


def expand_ids(value: str) -> list[int]:
    """The IDs an object string names: ``Image:19-21,30`` -> [19, 20, 21, 30].

    Ranges must go upwards and name at most MAX_IDS IDs in total, so a typo
    such as ``Image:19-250000000`` is an input error, not a huge list.
    """
    ranges = []
    for part in validate_object(value).split(":", 1)[1].split(","):
        first, _, last = part.partition("-")
        start, end = int(first), int(last or first)
        if end < start:
            raise InvalidObject(f"the range {part} goes backwards; write {end}-{start}")
        ranges.append(range(start, end + 1))
    # Plain subtraction: len() of a range past sys.maxsize raises OverflowError.
    if sum(r.stop - r.start for r in ranges) > MAX_IDS:
        raise InvalidObject(f"at most {MAX_IDS} IDs per transfer (got '{value}')")
    return [i for r in ranges for i in r]
