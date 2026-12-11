import re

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

    assert list(response.context["ongoing"]) == [job]
    assert list(response.context["finished"]) == []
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


def test_new_transfer_tab_explains_the_tool(logged_in):
    content = logged_in.get("/jobs/new").content.decode()

    assert (
        "Copy images, datasets or projects from another OMERO server into "
        "SciLifeLab OMERO." in content
    )
    assert '<ol class="flow">' in content
    assert "paste a new session token for the target server" in content
    assert "you log in with a session token, not a password" in content
    assert "<details>" in content and "Before you start" in content


def _make(job, status, **fields):
    TransferJob.objects.filter(pk=job.pk).update(status=status, **fields)
    return reload(job)


def _another(job, status, **fields):
    other = TransferJob.objects.create(
        owner=job.owner, source=job.source, target=job.target,
        source_group="g", target_group="g", source_user_label="a",
        object_spec="Image:7",
    )  # fmt: skip
    return _make(other, status, **fields)


def test_transfers_tab_splits_ongoing_and_finished(logged_in, job):
    from django.utils import timezone

    now = timezone.now()
    waiting = _another(job, "awaiting_target_login")
    retryable = _another(job, "failed", pack_finished_at=now)
    gone = _another(job, "failed", pack_finished_at=now, archive_deleted_at=now)
    done = _another(job, "completed")
    cancelled = _another(job, "cancelled")

    response = logged_in.get("/")

    ongoing = list(response.context["ongoing"])
    # Waiting for the user first, then by newest.
    assert ongoing == [retryable, waiting, job]
    assert set(response.context["finished"]) == {gone, done, cancelled}
    content = response.content.decode()
    assert "Finished (3)" in content
    assert "Log in to the target" in content and "Retry possible" in content
    assert 'class="badge needs_you"' in content


def test_transfers_tab_empty_state(logged_in):
    content = logged_in.get("/").content.decode()

    assert "You have no transfers yet." in content
    assert "Start a new transfer" in content


def test_rows_link_to_the_job_page(logged_in, job):
    content = logged_in.get("/").content.decode()

    assert f'data-href="/jobs/{job.pk}"' in content
    assert f'<a class="row-link" href="/jobs/{job.pk}">Dataset:1</a>' in content


def test_tabs_mark_the_current_page(logged_in, job):
    def current(path):
        content = logged_in.get(path).content.decode()
        return re.findall(r'aria-current="page">\s*(New transfer|Transfers)', content)

    assert current("/") == ["Transfers"]
    assert current("/jobs/new") == ["New transfer"]
    assert current(f"/jobs/{job.pk}") == ["Transfers"]


def test_job_page_links_back_to_transfers(logged_in, job):
    content = logged_in.get(f"/jobs/{job.pk}").content.decode()

    assert '<a class="back" href="/">← Back to transfers</a>' in content
    assert "Next step: Starting soon" in content  # nothing queued ahead of it


def test_tab_counts_ongoing_and_jobs_that_need_you(logged_in, job):
    _another(job, "awaiting_verification")
    _another(job, "completed")

    response = logged_in.get("/jobs/new")

    assert response.context["nav_counts"] == {"ongoing": 2, "needs_you": 1}
    assert "1 needs you" in response.content.decode()


def test_no_tabs_when_logged_out(client, db):
    content = client.get("/accounts/login/").content.decode()

    assert 'class="tabs"' not in content
    assert 'href="/admin/"' not in content
    assert "Log in to SciLifeLab OMERO data transfer" in content


@pytest.mark.parametrize("superuser", [True, False])
def test_admin_tab_shown_to_staff(client, db, superuser):
    make = get_user_model().objects
    staff = (
        make.create_superuser("root", password="x")
        if superuser
        else make.create_user("helper", password="x", is_staff=True)
    )
    client.force_login(staff)

    content = client.get("/").content.decode()

    assert re.search(r'<nav class="tabs".*<a href="/admin/">Admin</a>', content, re.S)


@pytest.mark.parametrize("path", ["/", "/jobs/new", "/jobs/{pk}"])
def test_admin_tab_hidden_from_ordinary_users(logged_in, job, path):
    content = logged_in.get(path.format(pk=job.pk)).content.decode()

    assert 'href="/admin/"' not in content


def test_ordinary_user_cannot_open_admin(logged_in):
    response = logged_in.get("/admin/")

    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")


@pytest.mark.parametrize("path", ["/", "/jobs/new", "/jobs/{pk}"])
def test_pages_carry_the_scilifelab_omero_identity(logged_in, job, settings, path):
    settings.OMERO_SITE_URL = "https://omero.example.org/"
    settings.OMERO_DOCS_URL = "https://omero.example.org/docs/"

    content = logged_in.get(path.format(pk=job.pk)).content.decode()

    assert '<link rel="stylesheet" href="/static/jobs/app.css">' in content
    assert 'href="/static/jobs/img/favicon-32x32.png"' in content
    assert (
        '<img src="/static/jobs/img/scilifelab_omero_logo.svg" alt="SciLifeLab OMERO"'
        in content
    )
    assert "· SciLifeLab OMERO</title>" in content
    assert '<a href="https://omero.example.org/">About SciLifeLab OMERO</a>' in content
    assert '<a href="https://omero.example.org/docs/">Documentation</a>' in content


def test_status_endpoint_lists_own_ongoing_jobs(logged_in, job, source, target):
    _another(job, "completed")
    stranger = get_user_model().objects.create_user("mallory", password="x")
    TransferJob.objects.create(
        owner=stranger, source=source, target=target, source_group="g",
        target_group="g", source_user_label="m", object_spec="Image:99",
    )  # fmt: skip

    response = logged_in.get("/jobs/status")

    assert response.json() == {"jobs": {str(job.pk): "queued"}}


def test_target_login_explains_the_token(logged_in, job):
    with_archive(job, "awaiting_target_login")

    content = logged_in.get(f"/jobs/{job.pk}").content.decode()

    assert 'class="tip"' in content and "obtain a session token here" in content
    assert "Paste a new session token for Target" in content


def test_queued_jobs_show_their_place_in_the_queue(logged_in, job):
    second = _another(job, "queued")
    someone_else = get_user_model().objects.create_user("mallory", password="x")
    TransferJob.objects.filter(pk=second.pk).update(owner=someone_else)
    third = _another(job, "queued")

    content = logged_in.get("/").content.decode()

    assert "Starting soon" in content  # the first queued job
    assert "Waiting to start (2 ahead)" in content  # behind someone else's job
    detail = logged_in.get(f"/jobs/{third.pk}").content.decode()
    assert "Next step: Waiting to start (2 ahead)" in detail


def test_pack_progress_while_packing(logged_in, job):
    job = _make(job, "packing", estimated_bytes=4096)
    folder = job.workdir / "archive.zip_folder" / "1"
    folder.mkdir(parents=True)
    (folder / "img.tif").write_bytes(b"x" * 1024)

    progress = logged_in.get(f"/jobs/{job.pk}/log").json()["progress"]

    assert progress == {"done": 1024, "total": 4096, "text": "about 1.0 KiB of 4.0 KiB"}
    assert 'id="progress"' in logged_in.get(f"/jobs/{job.pk}").content.decode()


def test_pack_progress_while_zipping_and_after(logged_in, job):
    job = _make(job, "packing")
    job.workdir.mkdir(parents=True)
    job.archive_path.write_bytes(b"zip")

    assert logged_in.get(f"/jobs/{job.pk}/log").json()["progress"] == {"zipping": True}

    _make(job, "awaiting_target_login")
    assert logged_in.get(f"/jobs/{job.pk}/log").json()["progress"] is None


def test_pack_progress_without_an_estimate(logged_in, job):
    job = _make(job, "packing")

    progress = logged_in.get(f"/jobs/{job.pk}/log").json()["progress"]

    assert progress == {"done": 0, "total": None, "text": "0 B so far"}


def test_retry_uses_the_kept_target_login(logged_in, job, enqueued):
    job = with_archive(job, "failed", pack_finished_at="2026-11-30T12:00:00Z")
    job.session_dir("target").mkdir(parents=True)

    response = logged_in.post(f"/jobs/{job.pk}/retry", follow=True)

    assert reload(job).status == "unpacking"
    assert enqueued == [("jobs.tasks.run_unpack", job.pk)]
    assert "Retrying the unpack with your earlier target login." in (
        response.content.decode()
    )


def test_retry_without_a_kept_login_asks_for_one(logged_in, job):
    job = with_archive(job, "failed", pack_finished_at="2026-11-30T12:00:00Z")

    response = logged_in.post(f"/jobs/{job.pk}/retry", follow=True)

    assert reload(job).status == "awaiting_target_login"
    assert "Log in to the target to unpack again." in response.content.decode()


def test_finished_list_shows_the_latest_50(logged_in, job, monkeypatch):
    monkeypatch.setattr(views, "FINISHED_PAGE", 2)
    _make(job, "completed")
    for _ in range(2):
        _another(job, "cancelled")

    response = logged_in.get("/")
    content = response.content.decode()

    assert len(response.context["finished"]) == 2
    assert "Finished (3)" in content
    assert '<a href="?finished=all#finished">Show all 3</a>' in content
    everything = logged_in.get("/?finished=all")
    assert len(everything.context["finished"]) == 3
    assert '<details id="finished" open>' in everything.content.decode()


def test_missing_email_is_pointed_out(logged_in, user):
    assert "Add an email address" in logged_in.get("/").content.decode()

    user.email = "sylvia@example.org"
    user.save()

    assert "Add an email address" not in logged_in.get("/").content.decode()
