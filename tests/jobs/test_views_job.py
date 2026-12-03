import pytest
from django.contrib.auth import get_user_model

from jobs import views
from jobs.models import TransferJob
from omero_transfer.errors import CredentialsRefused
from omero_transfer.secrets import TOKEN_LABEL

TOKEN = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def stranger(client, db):
    other = get_user_model().objects.create_user("mallory", password="x")
    client.force_login(other)
    return client


def reload(job):
    return TransferJob.objects.get(pk=job.pk)


def with_archive(job, status, **fields):
    job.workdir.mkdir(parents=True, exist_ok=True)
    job.archive_path.write_bytes(b"zip")
    TransferJob.objects.filter(pk=job.pk).update(status=status, **fields)
    return reload(job)


def test_list_shows_only_own_jobs(logged_in, job, target, source, db):
    other = get_user_model().objects.create_user("mallory", password="x")
    TransferJob.objects.create(
        owner=other, source=source, target=target, source_group="g",
        target_group="g", source_user_label="m", object_spec="Image:99",
    )  # fmt: skip

    response = logged_in.get("/")

    assert list(response.context["jobs"]) == [job]
    assert b"Image:99" not in response.content


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", ""), ("get", "/log"), ("post", "/cancel"), ("post", "/target-login"),
     ("post", "/retry"), ("post", "/confirm")],
)  # fmt: skip
def test_other_users_job_is_404(stranger, job, method, path):
    response = getattr(stranger, method)(f"/jobs/{job.pk}{path}")

    assert response.status_code == 404
    assert reload(job).status == "queued"


@pytest.mark.parametrize("path", ["/cancel", "/target-login", "/retry", "/confirm"])
def test_actions_require_post(logged_in, job, path):
    assert logged_in.get(f"/jobs/{job.pk}{path}").status_code == 405


def test_detail_shows_stage_times_and_size(logged_in, job):
    TransferJob.objects.filter(pk=job.pk).update(
        status="awaiting_target_login",
        pack_started_at="2026-11-30T12:00:00Z",
        pack_finished_at="2026-11-30T13:30:00Z",
        archive_size_bytes=2048,
    )

    content = logged_in.get(f"/jobs/{job.pk}").content.decode()

    assert "Pack started" in content and "2026-11-30 12:00" in content
    assert "2026-11-30 13:30" in content
    assert "2.0 KiB" in content
    assert "Waiting for you to log in to the target" in content


def test_log_endpoint_returns_lines_after_id(logged_in, job):
    job.log_many(["one", "two", "three"])
    first = job.lines.first().id

    data = logged_in.get(f"/jobs/{job.pk}/log?after={first}").json()

    assert [line["text"] for line in data["lines"]] == ["two", "three"]
    assert data["status"] == "queued" and data["done"] is False


def test_log_endpoint_done_when_finished(logged_in, job):
    job.move_to("cancelled")

    assert logged_in.get(f"/jobs/{job.pk}/log").json()["done"] is True


def test_log_endpoint_ignores_bad_after(logged_in, job):
    job.log("x")

    assert len(logged_in.get(f"/jobs/{job.pk}/log?after=abc").json()["lines"]) == 1


def test_cancel_button_cancels(logged_in, job, omero):
    response = logged_in.post(f"/jobs/{job.pk}/cancel")

    assert response.status_code == 302
    assert reload(job).status == "cancelled"


def test_cancel_finished_job_shows_error(logged_in, job):
    job.move_to("cancelled")

    response = logged_in.post(f"/jobs/{job.pk}/cancel", follow=True)

    assert b"cannot be cancelled" in response.content


def test_target_login_form_only_when_awaiting(logged_in, job):
    assert b'name="target_token"' not in logged_in.get(f"/jobs/{job.pk}").content

    with_archive(job, "awaiting_target_login")

    assert b'name="target_token"' in logged_in.get(f"/jobs/{job.pk}").content


def test_target_login_starts_unpack(logged_in, job, omero, enqueued):
    job = with_archive(job, "awaiting_target_login")

    response = logged_in.post(
        f"/jobs/{job.pk}/target-login",
        {"target_token": TOKEN},
    )

    assert response.status_code == 302
    assert reload(job).status == "unpacking"
    assert reload(job).target_user_label == TOKEN_LABEL


def test_target_login_takes_only_a_token(logged_in, job, omero, enqueued):
    job = with_archive(job, "awaiting_target_login")

    response = logged_in.post(
        f"/jobs/{job.pk}/target-login",
        {"target_auth": "password", "target_user": "bob", "target_password": "pw"},
    )

    form = response.context["target_form"]
    assert list(form.fields) == ["target_token"]
    assert set(form.errors) == {"target_token"}
    assert reload(job).status == "awaiting_target_login"


def test_target_login_refused_shows_field_error(logged_in, job, monkeypatch):
    job = with_archive(job, "awaiting_target_login")

    def refuse(job, actor, creds):
        raise CredentialsRefused("dst.example.org refused the token", where="d")

    monkeypatch.setattr(views, "provide_target_login", refuse)

    response = logged_in.post(
        f"/jobs/{job.pk}/target-login",
        {"target_token": TOKEN},
    )

    assert response.status_code == 200
    assert response.context["target_form"].errors["target_token"] == [
        "dst.example.org refused the token"
    ]
    assert TOKEN.encode() not in response.content


def test_retry_shown_only_with_archive(logged_in, job):
    TransferJob.objects.filter(pk=job.pk).update(
        status="failed", pack_finished_at="2026-11-30T12:00:00Z"
    )
    assert b"Retry unpack" not in logged_in.get(f"/jobs/{job.pk}").content

    with_archive(job, "failed")

    assert b"Retry unpack" in logged_in.get(f"/jobs/{job.pk}").content


def test_retry_moves_back_to_target_login(logged_in, job):
    job = with_archive(job, "failed", pack_finished_at="2026-11-30T12:00:00Z")

    logged_in.post(f"/jobs/{job.pk}/retry")

    assert reload(job).status == "awaiting_target_login"


def test_result_shows_link_and_checklist(logged_in, job):
    with_archive(
        job, "awaiting_verification", new_container_type="Dataset", new_container_id=7
    )

    content = logged_in.get(f"/jobs/{job.pk}").content.decode()

    assert 'href="https://dst.example.org/webclient/?show=dataset-7"' in content
    assert "Verify the transfer in OMERO.web on Target:" in content
    assert "Not transferred: Mask ROIs" in content
    assert "delete the archive" in content


def test_confirm_deletes_archive_and_completes(logged_in, job):
    job = with_archive(job, "awaiting_verification")

    logged_in.post(f"/jobs/{job.pk}/confirm")

    job = reload(job)
    assert job.status == "completed"
    assert not job.workdir.exists()


def test_target_login_hides_secrets_from_error_reports(logged_in, job):
    request = logged_in.post(f"/jobs/{job.pk}/target-login", {}).wsgi_request

    assert set(request.sensitive_post_parameters) == {"target_token"}


def test_home_explains_the_tool(logged_in):
    content = logged_in.get("/").content.decode()

    assert (
        "Copy images, datasets or projects from another OMERO server into the "
        "National OMERO Resource (NOR)." in content
    )
    assert "paste a new session token for the target server" in content
    assert "you log in with a session token, not a password" in content
    assert "<details>" in content and "Before you start" in content


def test_target_login_explains_the_token(logged_in, job):
    with_archive(job, "awaiting_target_login")

    content = logged_in.get(f"/jobs/{job.pk}").content.decode()

    assert 'class="tip"' in content and "obtain a session token here" in content
    assert "Paste a new session token for Target" in content
