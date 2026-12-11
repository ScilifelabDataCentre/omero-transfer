import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from jobs import health, queue
from jobs.models import AuditEvent, TransferJob

CHANGELIST = "/admin/jobs/transferjob/"


def reload(job):
    return TransferJob.objects.get(pk=job.pk)


def another(job, status, **fields):
    other = TransferJob.objects.create(
        owner=job.owner, source=job.source, target=job.target,
        source_group="g", target_group="g", source_user_label="a",
        object_spec="Image:7",
    )  # fmt: skip
    TransferJob.objects.filter(pk=other.pk).update(status=status, **fields)
    return reload(other)


@pytest.fixture
def staff(client, db):
    """Staff who may look at jobs but is not a superuser."""
    user = get_user_model().objects.create_user("sam", password="x", is_staff=True)
    user.user_permissions.add(Permission.objects.get(codename="view_transferjob"))
    client.force_login(user)
    return client


def act(client, action, *jobs):
    return client.post(
        CHANGELIST,
        {"action": action, "_selected_action": [job.pk for job in jobs]},
        follow=True,
    )


def test_needs_user_filter(admin_client, job):
    waiting = another(job, "awaiting_verification")
    another(job, "completed")

    response = admin_client.get(CHANGELIST, {"needs_user": "yes"})

    assert list(response.context["cl"].result_list) == [waiting]


def test_search_by_id_and_owner(admin_client, job):
    other = another(job, "completed")

    by_id = admin_client.get(CHANGELIST, {"q": str(other.pk)})
    by_owner = admin_client.get(CHANGELIST, {"q": "sylvia"})

    assert list(by_id.context["cl"].result_list) == [other]
    assert set(by_owner.context["cl"].result_list) == {job, other}


def test_superuser_cancels_selected(admin_client, job, omero):
    done = another(job, "completed")

    response = act(admin_client, "cancel_transfers", job, done)

    assert reload(job).status == "cancelled"
    assert reload(done).status == "completed"
    content = response.content.decode()
    assert "Cancelled 1." in content
    assert f"#{done.pk} (completed)" in content


def test_marks_only_stuck_transfers_failed(admin_client, job, omero, monkeypatch):
    monkeypatch.setattr(queue, "running_job_ids", lambda: {"rq-live"})
    stuck = another(job, "packing", rq_job_id="rq-dead")
    running = another(job, "unpacking", rq_job_id="rq-live")

    response = act(admin_client, "fail_stuck_transfers", job, stuck, running)

    stuck = reload(stuck)
    assert stuck.status == "failed"
    assert stuck.error_message == "marked as failed by an administrator"
    assert reload(running).status == "unpacking"
    assert reload(job).status == "queued"
    assert "Marked 1 as failed." in response.content.decode()
    event = AuditEvent.objects.get(action="job_failed", job=stuck)
    assert event.actor.username == "admin"


def test_plain_staff_gets_no_actions(staff, job):
    content = staff.get(CHANGELIST).content.decode()

    assert "cancel_transfers" not in content
    assert "Storage and health" not in content
    act(staff, "cancel_transfers", job)
    assert reload(job).status == "queued"


def test_storage_page(admin_client, job, archive_root, monkeypatch):
    monkeypatch.setattr(health, "worker_count", lambda: 2)
    monkeypatch.setattr(health.django_rq, "get_connection", lambda q: _Redis())
    TransferJob.objects.filter(pk=job.pk).update(archive_size_bytes=3 * 1024**2)

    assert "Storage and health" in admin_client.get(CHANGELIST).content.decode()
    response = admin_client.get(f"{CHANGELIST}storage/")

    content = response.content.decode()
    assert response.status_code == 200
    assert "the scheduler (manage.py maintain) has not run" in content
    assert "<td>2</td>" in content
    assert f"#{job.pk} Dataset:1" in content and "3.0 MiB" in content


def test_storage_page_is_for_superusers(staff):
    assert staff.get(f"{CHANGELIST}storage/").status_code == 403


class _Redis:
    def ping(self):
        return True
