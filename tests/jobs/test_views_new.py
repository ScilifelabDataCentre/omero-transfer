import pytest

from jobs import views
from jobs.models import OmeroServer, TransferJob
from jobs.preflight import Checked, PreflightFailed
from jobs.services import AlreadySubmitted

TOKEN = "0f8fad5b-d9cb-469f-a165-70867728950e"
SUBMISSION = "6b1e0c2a-3f4d-4e5a-9b8c-7d6e5f4a3b2c"


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def form_data(source, target):
    return {
        "source_server": source.pk, "source_auth": "password",
        "source_user": "alice", "source_password": "alice-pw",
        "source_group": "src-lab",
        "target_server": target.pk,
        "target_token": TOKEN, "target_group": "dst-lab",
        "object_spec": "Dataset:1", "merge": "on",
        "submission_id": SUBMISSION,
    }  # fmt: skip


@pytest.mark.parametrize("url", ["/", "/jobs/new"])
def test_anonymous_is_redirected_to_login(client, db, url):
    response = client.get(url)

    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/login/")


def test_login_page_renders(client, db):
    assert client.get("/accounts/login/").status_code == 200


def test_only_enabled_servers_offered(logged_in, source, target):
    OmeroServer.objects.create(
        name="Old", host="old.example.org", web_url="https://old/", enabled=False
    )
    OmeroServer.objects.create(
        name="Old ours", host="old2.example.org", web_url="https://old2/",
        enabled=False, receives_data=True,
    )  # fmt: skip

    fields = logged_in.get("/jobs/new").context["form"].fields

    assert [s.name for s in fields["source_server"].queryset] == ["Source"]
    assert [s.name for s in fields["target_server"].queryset] == ["Target"]


def test_our_server_cannot_be_the_source(logged_in, form_data, target):
    form_data["source_server"] = target.pk

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert set(form.errors) == {"source_server"}


def test_other_server_cannot_be_the_target(logged_in, form_data, source):
    form_data["target_server"] = source.pk

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert set(form.errors) == {"target_server"}


def test_target_asks_only_for_a_token(logged_in, form_data):
    form_data.update(target_auth="password", target_user="bob", target_password="pw")
    del form_data["target_token"]

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert [f.name for f in form.target_fields] == [
        "target_server", "target_token", "target_group",
    ]  # fmt: skip
    assert set(form.errors) == {"target_token"}


def test_password_side_requires_user_and_password(logged_in, form_data):
    form_data.update(source_user="", source_password="")

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert set(form.errors) == {"source_user", "source_password"}


def test_token_side_requires_token(logged_in, form_data):
    form_data["target_token"] = ""

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert set(form.errors) == {"target_token"}


def test_bad_object_spec_error_on_field(logged_in, form_data):
    form_data["object_spec"] = "Dataset 1"

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert "OBJ must look like" in form.errors["object_spec"][0]


def test_preflight_errors_shown_next_to_fields(logged_in, form_data, monkeypatch):
    def fail(spec, source, target):
        raise PreflightFailed(
            {"target_group": "group 'x' does not exist on dst", "__all__": "no space"}
        )

    monkeypatch.setattr(views, "preflight", fail)

    response = logged_in.post("/jobs/new", form_data)

    assert response.status_code == 200
    form = response.context["form"]
    assert form.errors["target_group"] == ["group 'x' does not exist on dst"]
    assert form.non_field_errors() == ["no space"]
    assert b"group &#x27;x&#x27; does not exist on dst" in response.content
    assert TransferJob.objects.count() == 0


def test_valid_submit_redirects_to_job(logged_in, form_data, monkeypatch, tmp_path):
    seen = {}

    def ok(spec, source, target):
        seen.update(spec=spec, source=source, target=target)
        return Checked(
            tmp_path / "s", tmp_path / "t", 1000, ["careful"], ["estimated: 1000 B"]
        )

    def submit(owner, spec, label, session, *, notes, submission_id, **target):
        seen.update(label=label, session=session, notes=notes, **target)
        seen.update(submission_id=submission_id)
        return TransferJob.objects.create(
            owner=owner, source=spec.source, target=spec.target,
            source_group="g", target_group="g", source_user_label=label,
            object_spec=spec.object_spec,
        )  # fmt: skip

    monkeypatch.setattr(views, "preflight", ok)
    monkeypatch.setattr(views, "submit_job", submit)

    response = logged_in.post("/jobs/new", form_data)

    job = TransferJob.objects.get()
    assert response.status_code == 302
    assert response["Location"] == f"/jobs/{job.pk}"
    assert seen["source"].user == "alice"
    assert seen["target"].user == TOKEN and seen["target"].password == TOKEN
    assert seen["spec"].merge is True and seen["spec"].estimated_bytes is None
    assert seen["label"] == "alice"
    assert seen["session"] == tmp_path / "s"
    # The target login from the form is kept for the unpack, as a token login.
    assert seen["target_session"] == tmp_path / "t"
    assert seen["target_user_label"] == "(session token)"
    assert seen["notes"] == ["estimated: 1000 B"]
    assert str(seen["submission_id"]) == SUBMISSION


def test_token_label_is_hidden(logged_in, form_data, monkeypatch, tmp_path):
    form_data.update(source_auth="token", source_token=TOKEN)
    labels = []
    monkeypatch.setattr(
        views, "preflight", lambda *a: Checked(tmp_path, tmp_path, 1, [], [])
    )

    def submit(owner, spec, label, session, *, notes, submission_id, **target):
        labels.append(label)
        raise RuntimeError("stop here")

    monkeypatch.setattr(views, "submit_job", submit)
    with pytest.raises(RuntimeError):
        logged_in.post("/jobs/new", form_data)

    assert labels == ["(session token)"]


def test_token_is_never_rendered(logged_in, form_data, monkeypatch):
    monkeypatch.setattr(
        views,
        "preflight",
        lambda *a: (_ for _ in ()).throw(PreflightFailed({"x": "y"})),
    )

    response = logged_in.post("/jobs/new", form_data)

    assert TOKEN.encode() not in response.content
    assert b"alice-pw" not in response.content


@pytest.mark.parametrize(
    "bad", ["Image:19-250000000", "Image:25-19", "Image:1-250000000000000000000"]
)
def test_unreasonable_ranges_rejected_on_field(logged_in, form_data, bad):
    form_data["object_spec"] = bad

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert "object_spec" in form.errors


def test_object_spec_longer_than_the_model_allows(logged_in, form_data):
    # 200 IDs are well under MAX_IDS but 2005 characters long.
    form_data["object_spec"] = "Image:" + ",".join(str(10**8 + i) for i in range(200))

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert "at most 1000 characters" in form.errors["object_spec"][0]
    assert not TransferJob.objects.exists()


def test_new_transfer_hides_secrets_from_error_reports(logged_in, form_data):
    form_data["object_spec"] = "bad"
    request = logged_in.post("/jobs/new", form_data).wsgi_request

    assert set(request.sensitive_post_parameters) == {
        "source_password", "source_token", "target_token",
    }  # fmt: skip


@pytest.mark.parametrize(
    "url", ["/accounts/password_reset/", "/accounts/password_change/"]
)
def test_only_login_and_logout_pages_exist(client, db, url):
    assert client.get(url).status_code == 404


def test_each_blank_form_gets_its_own_submission_id(logged_in, source, target):
    first, second = (logged_in.get("/jobs/new") for _ in range(2))
    first_id = first.context["form"]["submission_id"].value()
    second_id = second.context["form"]["submission_id"].value()

    assert first_id != second_id
    assert f'name="submission_id" value="{second_id}"' in second.content.decode()


def test_missing_submission_id_is_refused(logged_in, form_data, monkeypatch):
    del form_data["submission_id"]
    monkeypatch.setattr(views, "preflight", _never)

    form = logged_in.post("/jobs/new", form_data).context["form"]

    assert set(form.errors) == {"submission_id"}


def _never(*args):
    raise AssertionError("preflight must not run")


def test_resubmitted_form_leads_to_its_job(logged_in, form_data, job, monkeypatch):
    TransferJob.objects.filter(pk=job.pk).update(submission_id=SUBMISSION)
    monkeypatch.setattr(views, "preflight", _never)

    response = logged_in.post("/jobs/new", form_data, follow=True)

    assert response.redirect_chain == [(f"/jobs/{job.pk}", 302)]
    assert "This transfer was already submitted." in response.content.decode()
    assert TransferJob.objects.count() == 1


def _lost_to(job):
    def submit(*args, **kwargs):
        raise AlreadySubmitted(job)

    return submit


def test_parallel_post_discards_its_logins(
    logged_in, form_data, job, monkeypatch, tmp_path
):
    session = tmp_path / "preflight-late"
    target_session = tmp_path / "preflight-late-target"
    monkeypatch.setattr(
        views, "preflight", lambda *a: Checked(session, target_session, 1, [], [])
    )
    discarded = []
    monkeypatch.setattr(views, "submit_job", _lost_to(job))
    monkeypatch.setattr(
        views, "discard_login", lambda cli, creds: discarded.append(cli.session_dir)
    )

    response = logged_in.post("/jobs/new", form_data)

    assert response.status_code == 302
    assert response["Location"] == f"/jobs/{job.pk}"
    assert discarded == [session, target_session]


def test_someone_elses_submission_id_is_not_followed(
    client, form_data, job, monkeypatch, tmp_path
):
    from django.contrib.auth import get_user_model

    other = get_user_model().objects.create_user("mallory", password="x")
    client.force_login(other)
    TransferJob.objects.filter(pk=job.pk).update(submission_id=SUBMISSION)
    monkeypatch.setattr(
        views, "preflight", lambda *a: Checked(tmp_path, tmp_path, 1, [], [])
    )
    monkeypatch.setattr(views, "submit_job", _lost_to(job))
    monkeypatch.setattr(views, "discard_login", lambda cli, creds: None)

    response = client.post("/jobs/new", form_data)

    assert response.status_code == 200
    assert response.context["form"].non_field_errors() == [
        "This form was already used; reload it."
    ]


def test_confusing_fields_have_tips(logged_in, source, target):
    content = logged_in.get("/jobs/new").content.decode()

    # group and token on both sides, plus object and merge
    assert content.count('class="tip"') == 6
    assert "you must be a member" in content
    assert "The object you want to transfer" in content
    assert "obtain a session token here" in content
    assert "existing Project or Dataset with the same name" in content
