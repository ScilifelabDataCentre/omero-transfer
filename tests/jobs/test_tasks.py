import zipfile

import pytest

from jobs import tasks
from jobs.formatting import human_size
from jobs.models import AuditEvent, TransferJob
from omero_transfer.containers import archive_md5

TOKEN = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.fixture
def queued(job):
    job.session_dir("source").mkdir(parents=True)
    return job


@pytest.fixture
def unpacking(job):
    job.move_to("packing")
    job.move_to("awaiting_target_login", pack_finished_at="2026-11-30T12:00:00Z")
    job.workdir.mkdir(parents=True, exist_ok=True)
    job.archive_path.write_bytes(b"zip bytes")
    job.archive_md5 = archive_md5(job.archive_path)
    job.save()
    job.session_dir("target").mkdir(parents=True)
    job.move_to("unpacking")
    return job


def make_zip(path, recorded, packed):
    """An archive whose transfer.xml lists recorded, holding the files packed."""
    entries = "".join(
        f"<CLITransferServerPath><Path>{p}</Path></CLITransferServerPath>"
        for p in recorded
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("transfer.xml", f"<OME>{entries}</OME>")
        for name in packed:
            zf.writestr(name, b"x" * 2048)


def write_archive(job, recorded=("1/img.tif",), packed=("1/img.tif",)):
    def on_stream(args):
        if args[:2] == ["transfer", "pack"]:
            make_zip(job.archive_path, recorded, packed)

    return on_stream


def reload(job):
    return TransferJob.objects.get(pk=job.pk)


def test_pack_success_records_size_and_md5(queued, omero):
    omero.on_stream = write_archive(queued)
    omero.stream_lines = ["packing Dataset:1", "done"]

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "awaiting_target_login"
    assert job.pack_started_at and job.pack_finished_at
    size = job.archive_path.stat().st_size
    assert job.archive_size_bytes == size
    assert job.archive_md5 == archive_md5(job.archive_path)
    texts = list(job.lines.values_list("text", flat=True))
    assert texts[:2] == ["packing Dataset:1", "done"]
    assert f"archive size: {human_size(size)}" in texts
    assert omero.commands() == ["sessions", "pack", "logout"]
    assert ["transfer", "pack", "Dataset:1", str(job.archive_path)] in [
        args for _, args in omero.calls
    ]


def test_pack_checks_archive_layout(queued, omero):
    omero.on_stream = write_archive(queued)

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "awaiting_target_login"
    texts = list(job.lines.values_list("text", flat=True))
    assert "checking the archive folder layout" in texts
    assert "Archive layout OK, nothing to repair" in texts


def test_pack_repairs_repeated_folder_before_md5(queued, omero):
    omero.on_stream = write_archive(
        queued,
        recorded=["1/uploads/a/img.tif"],
        packed=["1/uploads/a/uploads/a/img.tif"],
    )

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "awaiting_target_login"
    with zipfile.ZipFile(job.archive_path) as zf:
        assert "1/uploads/a/img.tif" in zf.namelist()
    assert job.archive_md5 == archive_md5(job.archive_path)
    assert job.archive_size_bytes == job.archive_path.stat().st_size
    texts = list(job.lines.values_list("text", flat=True))
    assert any("Moved 1 file(s)" in t for t in texts)


def test_pack_unrepairable_archive_fails_and_keeps_it(queued, omero):
    omero.on_stream = write_archive(queued, recorded=["1/img.tif"], packed=[])

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "failed"
    assert job.error_message == "the archive cannot be unpacked as it is; see the log"
    assert job.pack_finished_at is None
    assert job.archive_path.exists()
    assert not (job.workdir / "sessions").exists()
    texts = list(job.lines.values_list("text", flat=True))
    assert any("are not in the archive" in t for t in texts)


def test_cancel_during_archive_repair(queued, omero, monkeypatch):
    omero.on_stream = write_archive(queued)
    repair = tasks.repair_archive

    def repair_then_cancel(job):
        usable = repair(job)
        TransferJob.objects.filter(pk=job.pk).update(cancel_requested=True)
        return usable

    monkeypatch.setattr(tasks, "repair_archive", repair_then_cancel)

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "cancelled"
    assert job.finished_at is not None
    assert not job.workdir.exists()
    assert "pack cancelled" in job.lines.values_list("text", flat=True)


def test_pack_failure_sets_failed(queued, omero):
    omero.stream_returncode = 2

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "failed"
    assert job.error_message == "pack failed (exit 2); see the log"
    assert job.finished_at is not None
    assert AuditEvent.objects.get().action == "job_failed"
    assert "logout" in omero.commands()


def test_pack_without_archive_fails(queued, omero):
    tasks.run_pack(queued.pk)

    assert reload(queued).status == "failed"


def test_pack_log_is_masked(queued, omero):
    omero.on_stream = write_archive(queued)
    omero.stream_lines = [f"Using session {TOKEN}"]

    tasks.run_pack(queued.pk)

    assert reload(queued).lines.first().text == "Using session (session token)"


def test_cancel_during_pack(queued, omero):
    def on_stream(args):
        TransferJob.objects.filter(pk=queued.pk).update(cancel_requested=True)

    omero.on_stream = on_stream
    omero.stream_lines = ["working"]

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "cancelled"
    assert job.finished_at is not None
    assert not job.workdir.exists()
    assert "logout" in omero.commands()


def test_pack_session_expired(queued, omero):
    omero.alive = False

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "failed"
    assert job.error_message == (
        "the session on src.example.org has expired; submit the transfer again"
    )
    assert "pack" not in omero.commands()


def test_pack_skips_cancelled_job(queued, omero):
    queued.move_to("cancelled")

    tasks.run_pack(queued.pk)

    assert omero.calls == []


def test_pack_not_enough_space(queued, omero):
    queued.estimated_bytes = 10**18
    queued.save()

    tasks.run_pack(queued.pk)

    job = reload(queued)
    assert job.status == "failed"
    assert job.error_message == "not enough free space on the archive volume"
    assert "pack" not in omero.commands()


def test_logout_runs_when_streamer_raises(queued, omero):
    def on_stream(args):
        raise RuntimeError("boom")

    omero.on_stream = on_stream

    with pytest.raises(RuntimeError):
        tasks.run_pack(queued.pk)

    assert "logout" in omero.commands()
    job = reload(queued)
    assert job.status == "failed"
    assert job.error_message == "pack stopped unexpectedly; see the log"


def test_stale_rq_job_does_not_start_unpack(unpacking, omero, monkeypatch):
    # The session was lost while rq job "rq-old" waited in the queue; the user
    # logged in again and "rq-new" was queued. "rq-old" must not run it.
    TransferJob.objects.filter(pk=unpacking.pk).update(rq_job_id="rq-new")
    monkeypatch.setattr(tasks, "_current_rq_id", lambda: "rq-old")

    tasks.run_unpack(unpacking.pk)

    job = reload(unpacking)
    assert job.status == "unpacking"
    assert job.unpack_started_at is None
    assert omero.commands() == []


def test_stale_rq_job_does_not_start_pack(queued, omero, monkeypatch):
    TransferJob.objects.filter(pk=queued.pk).update(rq_job_id="rq-new")
    monkeypatch.setattr(tasks, "_current_rq_id", lambda: "rq-old")

    tasks.run_pack(queued.pk)

    assert reload(queued).status == "queued"
    assert omero.commands() == []


def test_unpack_success_sets_container(unpacking, omero, monkeypatch):
    found = {}

    def find(cli, object_type, md5):
        found.update(object_type=object_type, md5=md5, logged_in=cli.logged_in)
        return ("Dataset", 42)

    monkeypatch.setattr(tasks, "find_new_container", find)
    TransferJob.objects.filter(pk=unpacking.pk).update(merge=True)
    omero.stream_lines = ["importing"]

    tasks.run_unpack(unpacking.pk)

    job = reload(unpacking)
    assert job.status == "awaiting_verification"
    assert job.unpack_started_at and job.unpack_finished_at
    assert (job.new_container_type, job.new_container_id) == ("Dataset", 42)
    assert found == {
        "object_type": "Dataset",
        "md5": job.archive_md5,
        "logged_in": True,
    }
    assert ["transfer", "unpack", "--merge", str(job.archive_path)] in [
        args for _, args in omero.calls
    ]
    assert omero.commands()[-1] == "logout"
    assert job.archive_path.exists()


def test_unpack_container_not_found_still_succeeds(unpacking, omero, monkeypatch):
    monkeypatch.setattr(tasks, "find_new_container", lambda *a: None)

    tasks.run_unpack(unpacking.pk)

    job = reload(unpacking)
    assert job.status == "awaiting_verification"
    assert "could not find the new container" in job.lines.last().text


def test_unpack_failure_keeps_archive(unpacking, omero):
    omero.stream_returncode = 1

    tasks.run_unpack(unpacking.pk)

    job = reload(unpacking)
    assert job.status == "failed"
    assert job.error_message == "unpack failed (exit 1); see the log"
    assert job.archive_path.exists()


def test_unpack_missing_archive_fails(unpacking, omero):
    unpacking.archive_path.unlink()

    tasks.run_unpack(unpacking.pk)

    job = reload(unpacking)
    assert job.status == "failed"
    assert job.error_message == "the archive is gone; submit the transfer again"
    assert omero.calls == []


def test_unpack_session_expired_asks_for_login_again(unpacking, omero):
    omero.alive = False

    tasks.run_unpack(unpacking.pk)

    job = reload(unpacking)
    assert job.status == "awaiting_target_login"
    assert "log in to the target again" in job.lines.last().text


def test_cancel_during_unpack_deletes_archive(unpacking, omero):
    def on_stream(args):
        TransferJob.objects.filter(pk=unpacking.pk).update(cancel_requested=True)

    omero.on_stream = on_stream
    omero.stream_lines = ["importing"]

    tasks.run_unpack(unpacking.pk)

    job = reload(unpacking)
    assert job.status == "cancelled"
    assert not job.workdir.exists()


def test_pack_failure_deletes_partial_archive(queued, omero):
    def on_stream(args):
        queued.archive_path.write_bytes(b"partial")

    omero.on_stream = on_stream
    omero.stream_returncode = 1

    tasks.run_pack(queued.pk)

    assert not queued.workdir.exists()


def test_unpack_does_not_start_after_keepalive_took_it_back(unpacking, omero):
    TransferJob.objects.filter(pk=unpacking.pk).update(status="awaiting_target_login")

    tasks.run_unpack(unpacking.pk)

    assert "unpack" not in omero.commands()


def test_duplicate_pack_run_is_harmless(queued, omero):
    queued.move_to("packing")  # another worker took it

    tasks.run_pack(queued.pk)

    assert omero.calls == []


def test_pack_keeps_token_session_open(queued, omero):
    # Logging out a token session ends every session joined with it (G2).
    TransferJob.objects.filter(pk=queued.pk).update(source_user_label="(session token)")
    omero.on_stream = write_archive(queued)

    tasks.run_pack(queued.pk)

    assert reload(queued).status == "awaiting_target_login"
    assert "logout" not in omero.commands()


@pytest.fixture
def queued_with_target_login(queued):
    queued.session_dir("target").mkdir()
    TransferJob.objects.filter(pk=queued.pk).update(target_user_label="(session token)")
    queued.refresh_from_db()
    return queued


def test_pack_hands_over_to_unpack_with_the_form_login(
    queued_with_target_login, omero, enqueued
):
    job = queued_with_target_login
    omero.on_stream = write_archive(job)

    tasks.run_pack(job.pk)

    job = reload(job)
    assert job.status == "unpacking"
    assert job.pack_finished_at is not None
    assert enqueued == [("jobs.tasks.run_unpack", job.pk)]
    assert job.session_dir("target").is_dir()


def test_expired_form_login_falls_back_to_asking(
    queued_with_target_login, omero, enqueued
):
    job = queued_with_target_login
    omero.on_stream = write_archive(job)
    tasks.run_pack(job.pk)
    omero.alive = False  # the target session closed before the unpack started

    tasks.run_unpack(job.pk)

    job = reload(job)
    assert job.status == "awaiting_target_login"
    assert "log in to the target again" in job.lines.last().text
    assert "unpack" not in omero.commands()


def test_pack_without_form_login_waits_for_the_user(queued, omero, enqueued):
    omero.on_stream = write_archive(queued)

    tasks.run_pack(queued.pk)

    assert reload(queued).status == "awaiting_target_login"
    assert enqueued == []


def test_unpack_keeps_token_session_open(unpacking, omero, monkeypatch):
    monkeypatch.setattr(tasks, "find_new_container", lambda *a: ("Dataset", 1))
    TransferJob.objects.filter(pk=unpacking.pk).update(
        target_user_label="(session token)"
    )

    tasks.run_unpack(unpacking.pk)

    assert reload(unpacking).status == "awaiting_verification"
    assert "logout" not in omero.commands()
