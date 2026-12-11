import pytest

from omero_transfer.cli import CommandResult, OmeroCli
from omero_transfer.errors import OmeroError
from omero_transfer.usage import ObjectNotReadable, object_usage


def cli_returning(tmp_path, result, calls):
    def runner(args, env, timeout=None):
        calls.append(list(args))
        return result

    return OmeroCli(tmp_path / "s", runner=runner)


def test_object_usage_sums_bytes(tmp_path):
    calls = []
    cli = cli_returning(tmp_path, CommandResult(0, "38463\n", "Using session"), calls)

    assert object_usage(cli, "Image:19-21") == 38463
    assert calls[0][1:] == ["fs", "usage", "--size-only", "Image:19,20,21"]


def test_object_usage_reports_unreadable_id(tmp_path):
    stderr = (
        "failed: 'graph-fail'\nfailed: cannot read ome.model.containers.Dataset[999]"
    )
    cli = cli_returning(tmp_path, CommandResult(0, "", stderr), [])

    with pytest.raises(ObjectNotReadable) as caught:
        object_usage(cli, "Dataset:1,999")

    assert caught.value.object_id == "Dataset:999"
    assert str(caught.value) == "Dataset:999 does not exist or you cannot read it"


def test_object_usage_other_failure(tmp_path):
    cli = cli_returning(tmp_path, CommandResult(1, "", "Traceback"), [])

    with pytest.raises(OmeroError):
        object_usage(cli, "Dataset:1")
