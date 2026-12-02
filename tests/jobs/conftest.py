import pytest
from django.contrib.auth import get_user_model

from jobs.models import OmeroServer, TransferJob


@pytest.fixture(autouse=True)
def archive_root(settings, tmp_path):
    settings.TRANSFER_ARCHIVE_ROOT = tmp_path / "archives"
    settings.TRANSFER_ARCHIVE_ROOT.mkdir()
    return settings.TRANSFER_ARCHIVE_ROOT


@pytest.fixture
def user(db):
    return get_user_model().objects.create_user("sylvia", password="x")


@pytest.fixture
def source(db):
    return OmeroServer.objects.create(
        name="Source", host="src.example.org", port=4064,
        web_url="https://src.example.org/",
    )  # fmt: skip


@pytest.fixture
def target(db):
    return OmeroServer.objects.create(
        name="Target", host="ssl://dst.example.org",
        web_url="https://dst.example.org/", receives_data=True,
    )  # fmt: skip


@pytest.fixture
def job(user, source, target):
    return TransferJob.objects.create(
        owner=user, source=source, target=target,
        source_group="src-lab", target_group="dst-lab",
        source_user_label="alice", object_spec="Dataset:1",
    )  # fmt: skip


@pytest.fixture
def omero(monkeypatch):
    from tests.jobs.fake_omero import FakeOmero

    return FakeOmero().install(monkeypatch)


@pytest.fixture
def enqueued(monkeypatch):
    calls = []

    def enqueue(func, *args):
        calls.append((func, *args))
        return f"rq-{len(calls)}"

    monkeypatch.setattr("jobs.queue.enqueue", enqueue)
    return calls
