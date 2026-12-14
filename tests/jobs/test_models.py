import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from jobs.audit import record
from jobs.models import (
    AuditEvent,
    InvalidTransition,
    JobLogLine,
    OmeroServer,
    TransferJob,
)

TOKEN = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [("ssl://a.org", 4064, 4064), ("wss://a.org", 4064, 443), ("a.org", 4065, 4065)],
)
def test_effective_port(host, port, expected):
    assert OmeroServer(host=host, port=port).effective_port == expected


@pytest.mark.parametrize("host", ["http://a.org", "a b.org", "", "ssl://"])
def test_clean_rejects_bad_hosts(db, host):
    server = OmeroServer(name="x", host=host, web_url="https://a.org/")
    with pytest.raises(ValidationError):
        server.full_clean()


def test_clean_accepts_ssl_host(db):
    OmeroServer(name="x", host="ssl://a.org", web_url="https://a.org/").full_clean()


def test_server_cli_uses_its_port(tmp_path):
    cli = OmeroServer(host="a.org", port=4065).cli(tmp_path / "s")
    assert cli.default_port == 4065
    assert cli.session_dir == tmp_path / "s"


def test_all_eight_states():
    assert [value for value, _ in TransferJob.Status.choices] == [
        "queued", "packing", "awaiting_target_login", "unpacking",
        "awaiting_verification", "completed", "failed", "cancelled",
    ]  # fmt: skip


def test_new_job_is_queued(job):
    assert job.status == "queued"
    assert job.created_at is not None


def test_allowed_transition_sets_fields(job):
    job.move_to("packing", pack_started_at="2026-11-30T12:00:00Z")
    job.refresh_from_db()

    assert job.status == "packing"
    assert job.pack_started_at.isoformat() == "2026-11-30T12:00:00+00:00"


def test_forbidden_transition_raises(job):
    job.move_to("cancelled")
    with pytest.raises(InvalidTransition):
        job.move_to("packing")
    job.refresh_from_db()
    assert job.status == "cancelled"


def test_retry_path_is_allowed(job):
    for status in ("packing", "awaiting_target_login", "unpacking", "failed"):
        job.move_to(status)
    job.move_to("awaiting_target_login")
    job.move_to("unpacking")
    job.move_to("awaiting_target_login")  # session expired before unpack started


def test_paths(job, archive_root):
    assert job.workdir == archive_root / f"job-{job.pk}"
    assert job.archive_path == archive_root / f"job-{job.pk}" / "archive.zip"
    assert job.session_dir("target") == job.workdir / "sessions" / "target"


def test_object_spec_is_validated(job):
    job.object_spec = "Dataset 1"
    with pytest.raises(ValidationError):
        job.full_clean()


def test_log_is_masked(job):
    job.log(f"Using session {TOKEN}")
    job.log_many(["a", f"b {TOKEN}"])

    assert list(JobLogLine.objects.filter(job=job).values_list("text", flat=True)) == [
        "Using session (session token)", "a", "b (session token)",
    ]  # fmt: skip


def test_audit_detail_is_masked(job, user):
    event = record("job_submitted", actor=user, job=job, note=f"token {TOKEN}")

    assert AuditEvent.objects.get().pk == event.pk
    assert event.detail == {"note": "token (session token)"}
    assert event.action == "job_submitted"


def test_new_container_url(job):
    assert job.new_container_url is None
    job.new_container_type, job.new_container_id = "Dataset", 7

    assert job.new_container_url == "https://dst.example.org/webclient/?show=dataset-7"


def test_move_to_refuses_stale_status(job):
    stale = TransferJob.objects.get(pk=job.pk)
    job.move_to("packing")

    with pytest.raises(InvalidTransition):
        stale.move_to("cancelled")
    job.refresh_from_db()
    assert job.status == "packing"


def test_waiting_for_target_login_records_when(job):
    job.move_to("packing")
    before = timezone.now()

    job.move_to("awaiting_target_login")

    assert job.awaiting_login_since >= before


def test_servers_are_not_ours_unless_ticked():
    field = OmeroServer._meta.get_field("receives_data")

    assert OmeroServer().receives_data is False
    assert field.verbose_name == "Ours (receives data)"
    assert field.help_text == (
        "Ticked: users can transfer into this server only. "
        "Not ticked: users can transfer from this server only."
    )


@pytest.mark.parametrize(
    ("status", "fields", "phase", "next_step"),
    [
        ("queued", {}, "running", "Waiting to start"),
        ("packing", {}, "running", "Packing"),
        ("awaiting_target_login", {}, "needs_you", "Log in to the target"),
        ("unpacking", {}, "running", "Unpacking"),
        ("awaiting_verification", {}, "needs_you", "Check the result"),
        ("completed", {}, "done", "Done"),
        ("cancelled", {}, "cancelled", "Cancelled"),
        ("failed", {}, "failed", "Failed"),
        ("failed", {"pack_finished_at": True}, "needs_you", "Retry possible"),
        (
            "failed",
            {"pack_finished_at": True, "archive_deleted_at": True},
            "failed",
            "Failed",
        ),
    ],
)
def test_phase_and_next_step(job, status, fields, phase, next_step):
    now = timezone.now()
    TransferJob.objects.filter(pk=job.pk).update(
        status=status, **{name: now for name in fields}
    )
    job.refresh_from_db()

    assert (job.phase, job.next_step) == (phase, next_step)
    assert TransferJob.objects.ongoing().filter(pk=job.pk).exists() == (
        phase in ("running", "needs_you")
    )
    assert TransferJob.objects.finished().filter(pk=job.pk).exists() == (
        phase not in ("running", "needs_you")
    )
    assert TransferJob.objects.counts() == {
        "ongoing": int(phase in ("running", "needs_you")),
        "needs_you": int(phase == "needs_you"),
    }
