import hashlib

import pytest

from omero_transfer.cli import CommandResult, OmeroCli
from omero_transfer.containers import archive_md5, find_new_container, web_link

MD5 = "0123456789abcdef0123456789abcdef"


class QueryRunner:
    """Answers `omero hql` by the first word after `from` in the query."""

    def __init__(self, answers, fail=False):
        self.answers = answers
        self.fail = fail
        self.queries = []

    def __call__(self, args, env, timeout=None):
        query = args[-1]
        self.queries.append(query)
        self.args = list(args)
        if self.fail:
            return CommandResult(1, "", "boom")
        entity = query.split(" from ", 1)[1].split()[0]
        value = self.answers.get(entity)
        row = "0" if value is None else f"0,{value}"
        return CommandResult(0, f"#,Col1\n{row}\n")


def cli(tmp_path, runner):
    return OmeroCli(tmp_path / "s", runner=runner)


def test_image_found_by_md5(tmp_path):
    runner = QueryRunner({"Image": 12})

    assert find_new_container(cli(tmp_path, runner), "Image", MD5) == ("Image", 12)
    assert runner.queries[0].count(f"mv.value = '{MD5}'") == 1
    assert "mv.name = 'md5'" in runner.queries[0]


def test_dataset_found_via_image(tmp_path):
    runner = QueryRunner({"Image": 12, "DatasetImageLink": 7})

    assert find_new_container(cli(tmp_path, runner), "Dataset", MD5) == ("Dataset", 7)
    assert "l.child.id = 12" in runner.queries[1]


def test_project_found_via_dataset(tmp_path):
    runner = QueryRunner({"Image": 12, "DatasetImageLink": 7, "ProjectDatasetLink": 3})

    assert find_new_container(cli(tmp_path, runner), "Project", MD5) == ("Project", 3)


def test_screen_found_via_plate(tmp_path):
    runner = QueryRunner({"Image": 12, "Well": 4, "ScreenPlateLink": 2})

    assert find_new_container(cli(tmp_path, runner), "Screen", MD5) == ("Screen", 2)
    assert find_new_container(cli(tmp_path, runner), "Plate", MD5) == ("Plate", 4)


def test_none_when_no_image(tmp_path):
    assert find_new_container(cli(tmp_path, QueryRunner({})), "Dataset", MD5) is None


def test_none_when_parent_missing(tmp_path):
    runner = QueryRunner({"Image": 12})

    assert find_new_container(cli(tmp_path, runner), "Dataset", MD5) is None


def test_none_when_query_fails(tmp_path):
    runner = QueryRunner({}, fail=True)

    assert find_new_container(cli(tmp_path, runner), "Dataset", MD5) is None


def test_queries_current_group_only(tmp_path):
    runner = QueryRunner({"Image": 12})
    find_new_container(cli(tmp_path, runner), "Image", MD5)

    # --all would search every group the user can see, not the target group.
    assert runner.args[:-1] == ["omero", "hql", "-q", "--style", "csv", "--limit", "1"]


@pytest.mark.parametrize("bad", ["", "xyz", MD5.upper(), MD5 + "' or '1'='1"])
def test_rejects_non_hex_md5(tmp_path, bad):
    with pytest.raises(ValueError):
        find_new_container(cli(tmp_path, QueryRunner({})), "Image", bad)


def test_archive_md5_matches_hashlib(tmp_path):
    archive = tmp_path / "a.zip"
    archive.write_bytes(b"x" * (3 * 1024 * 1024 + 5))

    assert archive_md5(archive) == hashlib.md5(archive.read_bytes()).hexdigest()


def test_web_link():
    assert web_link("https://w.example/", "Dataset", 7) == (
        "https://w.example/webclient/?show=dataset-7"
    )
