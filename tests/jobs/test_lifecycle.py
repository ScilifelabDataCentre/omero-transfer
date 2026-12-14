"""One job through the whole flow, with the real checks, tasks and views.

Only omero is faked; each task the code queues is run here by hand, as a
worker would.
"""

import pytest
from django.core import mail

from jobs import preflight, tasks
from jobs.models import AuditEvent, TransferJob
from tests.jobs.test_tasks import write_archive

TOKEN = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.fixture
def sylvia(client, user):
    user.email = "sylvia@example.org"
    user.save()
    client.force_login(user)
    return client


@pytest.fixture(autouse=True)
def reachable(monkeypatch):
    monkeypatch.setattr(preflight, "is_reachable", lambda host, port: True)


@pytest.fixture
def form(source, target):
    return {
        "source_server": source.pk, "source_auth": "password",
        "source_user": "alice", "source_password": "alice-pw",
        "source_group": "src-lab",
        "target_server": target.pk,
        "target_token": TOKEN, "target_group": "dst-lab",
        "object_spec": "Dataset:1",
        "submission_id": "6b1e0c2a-3f4d-4e5a-9b8c-7d6e5f4a3b2c",
    }  # fmt: skip


def submit(client, form, enqueued):
    response = client.post("/jobs/new", form)
    job = TransferJob.objects.get()
    assert response["Location"] == f"/jobs/{job.pk}"
    assert enqueued == [("jobs.tasks.run_pack", job.pk)]
    return job


def test_from_form_to_completed_with_one_token(
    sylvia, form, omero, enqueued, monkeypatch
):
    monkeypatch.setattr(tasks, "find_new_container", lambda *a: ("Dataset", 42))
    job = submit(sylvia, form, enqueued)
    omero.on_stream = write_archive(job)

    tasks.run_pack(job.pk)

    job.refresh_from_db()
    assert job.status == "unpacking"  # the login from the form is still open
    assert enqueued[-1] == ("jobs.tasks.run_unpack", job.pk)
    assert mail.outbox == []  # nothing needed from the user yet

    tasks.run_unpack(job.pk)

    job.refresh_from_db()
    assert job.status == "awaiting_verification"
    [message] = mail.outbox
    assert message.to == ["sylvia@example.org"]
    assert message.subject == f"Transfer #{job.pk}: check the result"
    assert f"https://transfer.example.org/jobs/{job.pk}" in message.body
    assert TOKEN not in message.body

    sylvia.post(f"/jobs/{job.pk}/confirm")

    job.refresh_from_db()
    assert job.status == "completed"
    assert not job.workdir.exists()
    # The target token login is never logged out: that would end OMERO.web.
    assert (str(job.session_dir("target")), ["logout"]) not in omero.calls
    assert (str(job.session_dir("source")), ["logout"]) in omero.calls
    assert list(
        AuditEvent.objects.order_by("at", "pk").values_list("action", flat=True)
    ) == [
        "job_submitted",
        "target_login",
        "result_confirmed",
        "archive_deleted",
    ]


def test_expired_form_login_asks_for_a_token_and_emails(
    sylvia, form, omero, enqueued, monkeypatch
):
    monkeypatch.setattr(tasks, "find_new_container", lambda *a: ("Dataset", 42))
    job = submit(sylvia, form, enqueued)
    omero.on_stream = write_archive(job)
    tasks.run_pack(job.pk)
    omero.alive = False  # the target session closed during the pack

    tasks.run_unpack(job.pk)

    job.refresh_from_db()
    assert job.status == "awaiting_target_login"
    [message] = mail.outbox
    assert message.subject == f"Transfer #{job.pk}: log in to Target to unpack"
    page = sylvia.get(f"/jobs/{job.pk}").content.decode()
    assert "Waiting for you to log in to the target" in page

    omero.alive = True
    sylvia.post(f"/jobs/{job.pk}/target-login", {"target_token": TOKEN})
    tasks.run_unpack(job.pk)

    job.refresh_from_db()
    assert job.status == "awaiting_verification"
