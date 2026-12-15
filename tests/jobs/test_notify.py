from datetime import timedelta

import pytest
from django.core import mail
from django.urls import set_script_prefix
from django.utils import timezone

from jobs import lifecycle, maintenance, notify
from jobs.models import TransferJob


@pytest.fixture
def owned(job, user):
    user.email = "sylvia@example.org"
    user.save()
    return TransferJob.objects.get(pk=job.pk)


def with_archive(job, status, **fields):
    job.workdir.mkdir(parents=True, exist_ok=True)
    job.archive_path.write_bytes(b"zip")
    TransferJob.objects.filter(pk=job.pk).update(status=status, **fields)
    return TransferJob.objects.get(pk=job.pk)


def test_failure_is_emailed_once(owned):
    lifecycle.fail(owned, "pack failed (exit 1); see the log")

    [message] = mail.outbox
    assert message.subject == f"Transfer #{owned.pk} failed"
    assert "pack failed (exit 1); see the log" in message.body
    assert f"https://transfer.example.org/jobs/{owned.pk}" in message.body


@pytest.fixture
def under_transfer(settings):
    # The worker and scheduler run django.setup(), which sets this prefix.
    settings.TRANSFER_SITE_URL = "https://omero.scilifelab.se/transfer"
    set_script_prefix("/transfer")
    yield
    set_script_prefix("/")


def test_link_has_the_prefix_once(owned, under_transfer):
    lifecycle.fail(owned, "pack failed")

    [message] = mail.outbox
    link = f"https://omero.scilifelab.se/transfer/jobs/{owned.pk}"
    assert link in message.body
    assert "/transfer/transfer/" not in message.body


def test_needs_target_login_is_emailed(owned):
    owned = with_archive(owned, "unpacking")

    lifecycle.wait_for_target_login(owned, "the session expired")

    [message] = mail.outbox
    assert "paste a new session token for Target" in message.body


def test_no_email_without_an_address(job):
    lifecycle.fail(job, "pack failed")

    assert mail.outbox == []


def test_no_email_when_notifications_are_off(owned, settings):
    settings.TRANSFER_NOTIFY = False

    assert notify.job_failed(owned) is False
    assert mail.outbox == []


def test_a_mail_outage_does_not_break_the_job(owned, monkeypatch, caplog):
    def down(*args, **kwargs):
        raise ConnectionRefusedError("smtp down")

    monkeypatch.setattr(notify, "send_mail", down)

    lifecycle.fail(owned, "pack failed")

    assert TransferJob.objects.get(pk=owned.pk).status == "failed"
    assert "could not email the owner" in caplog.text


@pytest.mark.parametrize(
    ("status", "anchor", "fields"),
    [
        ("awaiting_target_login", "awaiting_login_since", {}),
        ("awaiting_verification", "unpack_finished_at", {}),
        ("failed", "finished_at", {"pack_finished_at": timezone.now()}),
    ],
)
def test_reminder_a_day_before_the_archive_goes(
    owned, settings, status, anchor, fields
):
    settings.TRANSFER_RETENTION_DAYS = 7
    now = timezone.now()
    since = now - timedelta(days=6, hours=2)
    job = with_archive(owned, status, **{anchor: since}, **fields)

    assert maintenance.remind_before_purge(now) == [job.pk]
    assert maintenance.remind_before_purge(now + timedelta(hours=1)) == []

    [message] = mail.outbox
    assert message.subject == f"Transfer #{job.pk}: the archive will be deleted soon"
    deleted = since + timedelta(days=7)
    assert deleted.strftime("%Y-%m-%d %H:%M") in message.body


def test_no_reminder_too_early_or_after_the_purge(owned):
    now = timezone.now()
    with_archive(
        owned, "awaiting_verification", unpack_finished_at=now - timedelta(days=3)
    )

    assert maintenance.remind_before_purge(now) == []
    assert maintenance.remind_before_purge(now + timedelta(days=10)) == []


def test_no_reminder_for_a_failed_pack(owned):
    now = timezone.now()
    with_archive(owned, "failed", finished_at=now - timedelta(days=6, hours=2))

    assert maintenance.remind_before_purge(now) == []


def test_a_new_wait_gets_a_new_reminder(owned):
    now = timezone.now()
    job = with_archive(
        owned,
        "failed",
        finished_at=now - timedelta(days=6, hours=2),
        pack_finished_at=now,
        reminded_at=now,
    )

    job.move_to("awaiting_target_login")

    assert TransferJob.objects.get(pk=job.pk).reminded_at is None
