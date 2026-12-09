import itertools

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
def rq_ids_at_enqueue():
    """(job pk, rq id queued with, rq id saved on the job at that moment)."""
    return []


@pytest.fixture
def enqueued(monkeypatch, rq_ids_at_enqueue):
    calls = []
    ids = (f"rq-{n}" for n in itertools.count(1))
    monkeypatch.setattr("jobs.queue.new_job_id", lambda: next(ids))

    def enqueue(func, *args, job_id):
        calls.append((func, *args))
        saved = TransferJob.objects.get(pk=args[0]).rq_job_id
        rq_ids_at_enqueue.append((args[0], job_id, saved))
        return job_id

    monkeypatch.setattr("jobs.queue.enqueue", enqueue)
    return calls
