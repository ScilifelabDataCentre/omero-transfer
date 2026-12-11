import pytest

from omero_transfer.errors import (
    GroupNotFound,
    GroupSwitchFailed,
    NotGroupMember,
    OmeroError,
    group_switch_error,
    is_credential_failure,
)


@pytest.mark.parametrize(
    "output",
    [
        "... cannot request password ...",
        "... 3 incorrect password attempts ...",
        "... Password check failed ...",
        "... Unknown user alice ...",
    ],
)
def test_refused_credentials_are_recognised(output):
    assert is_credential_failure(output)


@pytest.mark.parametrize("output", ["Connection refused", "Ice.DNSException", ""])
def test_other_failures_are_not_credential_failures(output):
    assert not is_credential_failure(output)


def test_error_keeps_where_and_output_out_of_the_message():
    error = OmeroError("boom", where="omero.example.org", output="secret-ish")

    assert error.where == "omero.example.org"
    assert error.output == "secret-ish"
    assert str(error) == "boom"


def test_missing_group():
    error = group_switch_error("ome.ApiUsageException ...", "lab", "h")

    assert isinstance(error, GroupNotFound)
    assert str(error) == "group 'lab' does not exist on h"


def test_group_without_membership():
    error = group_switch_error("omero.SecurityViolation ...", "lab", "h")

    assert isinstance(error, NotGroupMember)
    assert str(error) == "group 'lab' exists on h but you are not a member of it"


def test_other_group_switch_failure_includes_the_output():
    error = group_switch_error("something odd", "lab", "h")

    assert isinstance(error, GroupSwitchFailed)
    assert str(error) == "could not switch to group 'lab' on h:\nsomething odd"
