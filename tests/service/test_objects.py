import pytest

from omero_transfer.objects import (
    InvalidObject,
    expand_ids,
    object_type,
    validate_object,
)


@pytest.mark.parametrize(
    "value",
    [
        "Image:19",
        "Dataset:1",
        "Image:19-25",
        "Dataset:1,4,7",
        "Project:3",
        "Plate:2",
        "Screen:5",
        "Image:1-3,7,9-10",
    ],
)
def test_accepts_what_the_script_accepts(value):
    assert validate_object(value) == value


def test_strips_surrounding_whitespace():
    assert validate_object(" Dataset:1 ") == "Dataset:1"


@pytest.mark.parametrize(
    "value",
    [
        "dataset:1",
        "Image:",
        "Image:a",
        "Image:1-",
        "Image:1,,2",
        "Image 1",
        "Well:1",
        "",
    ],
)
def test_rejects_what_the_script_rejects(value):
    with pytest.raises(InvalidObject):
        validate_object(value)


def test_error_message_matches_the_script():
    with pytest.raises(InvalidObject) as excinfo:
        validate_object("Image:a")

    assert str(excinfo.value) == (
        "OBJ must look like Image:19, Dataset:1,4,7 or Image:19-25 (got 'Image:a')"
    )


def test_object_type_is_the_part_before_the_colon():
    assert object_type("Plate:2") == "Plate"


def test_expand_ids():
    assert expand_ids("Image:19-21,30") == [19, 20, 21, 30]
    assert expand_ids(" Dataset:1 ") == [1]


@pytest.mark.parametrize(
    "bad",
    [
        "Image:19-250000000",
        "Image:25-19",
        "Image:1-6000,7000-12000",
        "Image:1-250000000000000000000",  # too long for len(range(...))
    ],
)
def test_expand_ids_rejects_unreasonable_ranges(bad):
    with pytest.raises(InvalidObject):
        expand_ids(bad)
