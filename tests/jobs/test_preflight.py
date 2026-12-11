from types import SimpleNamespace

import pytest

from jobs import preflight as pf
from jobs.models import TransferJob
from jobs.preflight import Checked, Credentials, PreflightFailed, credentials
from jobs.services import JobSpec
from omero_transfer.cli import CommandResult

TOKEN = "0f8fad5b-d9cb-469f-a165-70867728950e"
ALICE = Credentials("alice", "alice-pw")
BOB = Credentials("bob", "bob-pw")


@pytest.fixture
def reachable(monkeypatch):
    down = set()
    monkeypatch.setattr(pf, "is_reachable", lambda host, port: host not in down)
    return down


@pytest.fixture
def spec(source, target):
    return JobSpec(
        source=source, target=target, source_group="src-lab",
        target_group="dst-lab", object_spec="Dataset:1", merge=False,
    )  # fmt: skip


def run(spec, source=ALICE, target=BOB):
    return pf.preflight(spec, source, target)


def leftovers(archive_root):
    return sorted(p.name for p in archive_root.iterdir())


def test_unreachable_server_error_on_server_field(spec, omero, reachable):
    reachable.add("ssl://dst.example.org")

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert caught.value.errors == {
        "target_server": "dst.example.org:4064 is not reachable. Check the hostname "
        "and that the server is reachable from your network."
    }
    assert omero.calls == []


def test_refused_source_login_on_user_field(spec, omero, reachable, archive_root):
    omero.refuse_users.add("alice")

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert set(caught.value.errors) == {"source_user"}
    assert leftovers(archive_root) == []


def test_errors_from_both_sides_are_reported(spec, omero, reachable, archive_root):
    omero.refuse_users.add("alice")
    omero.bad_groups["dst-lab"] = "omero.SecurityViolation: not a member"

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert set(caught.value.errors) == {"source_user", "target_group"}
    assert "not a member" in caught.value.errors["target_group"]
    assert TransferJob.objects.count() == 0
    assert leftovers(archive_root) == []
    assert "logout" in omero.commands()


def test_token_error_goes_on_token_field(spec, omero, reachable):
    omero.refuse_users.add(TOKEN)

    with pytest.raises(PreflightFailed) as caught:
        run(spec, source=credentials("token", "", "", TOKEN))

    assert set(caught.value.errors) == {"source_token"}
    assert TOKEN not in caught.value.errors["source_token"]


def test_unreadable_object_on_object_field(spec, omero, reachable, archive_root):
    omero.usage = CommandResult(
        0, "", "failed: cannot read ome.model.containers.Dataset[1]"
    )

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert caught.value.errors == {
        "object_spec": "Dataset:1 does not exist or you cannot read it"
    }
    assert leftovers(archive_root) == []


def test_not_enough_space(spec, omero, reachable):
    omero.usage = CommandResult(0, f"{10**18}\n")

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert caught.value.errors["__all__"].startswith(
        "Not enough space for this transfer: needs about"
    )


def test_space_counts_queued_jobs(spec, omero, reachable, job, monkeypatch):
    free = 10_000
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: type("U", (), {"free": free})
    )
    omero.usage = CommandResult(0, "3000\n")  # needs 9000
    assert run(spec).estimated_bytes == 3000

    TransferJob.objects.filter(pk=job.pk).update(estimated_bytes=2500)  # holds 7500
    with pytest.raises(PreflightFailed):
        run(spec)


def test_space_allows_for_an_archive_repair(spec, omero, reachable, monkeypatch):
    # pack peaks at 2x; repairing the zip (zip + files + new zip) at 3x.
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: type("U", (), {"free": 10_000})
    )
    omero.usage = CommandResult(0, "3000\n")  # needs 9000
    assert run(spec).estimated_bytes == 3000

    omero.usage = CommandResult(0, "3500\n")  # needs 10500
    with pytest.raises(PreflightFailed) as caught:
        run(spec)
    assert "needs about 10.3 KiB" in caught.value.errors["__all__"]


def test_space_reserves_3x_for_jobs_not_yet_packed(
    spec, omero, reachable, job, monkeypatch
):
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: type("U", (), {"free": 10_000})
    )
    omero.usage = CommandResult(0, "1000\n")  # needs 3000
    TransferJob.objects.filter(pk=job.pk).update(estimated_bytes=2500)  # holds 7500

    with pytest.raises(PreflightFailed):
        run(spec)


def test_plate_warning(source, target, omero, reachable):
    plate = JobSpec(source, target, "src-lab", "dst-lab", "Plate:3", False)

    checked = run(plate)

    assert checked.warnings == [
        "Plates and Screens need omero.policy.binary_access relaxed on "
        "src.example.org, or pack will fail"
    ]


def test_success_keeps_both_sessions(spec, omero, reachable, archive_root):
    checked = run(spec, target=credentials("token", "", "", TOKEN))

    assert isinstance(checked, Checked)
    assert checked.estimated_bytes == 1000
    assert checked.source_session.exists() and checked.target_session.exists()
    assert leftovers(archive_root) == sorted(
        [checked.source_session.name, checked.target_session.name]
    )
    assert "logout" not in omero.commands()


def test_token_used_as_user_and_password():
    assert credentials("token", "ignored", "ignored", TOKEN) == Credentials(
        TOKEN, TOKEN, "token"
    )
    assert credentials("password", "alice", "pw", "") == Credentials("alice", "pw")


def test_repr_never_shows_a_token_or_password():
    token = credentials("token", "", "", TOKEN)
    pw = credentials("password", "alice", "pw-secret", "")

    assert TOKEN not in repr(token)
    assert TOKEN not in repr((token, pw))  # e.g. the `sides` local
    assert "(session token)" in repr(token)
    assert "alice" in repr(pw)
    assert "pw-secret" not in repr(pw)


def test_error_message_is_masked_first_line():
    error = pf.GroupSwitchFailed(
        f"could not switch to group 'x' on h:\nUsing session {TOKEN}", where="h"
    )

    assert pf.field_errors("target", error, Credentials("bob", "pw")) == {
        "target_group": "could not switch to group 'x' on h:"
    }


def test_password_not_stored(spec, omero, reachable, user, enqueued):
    from jobs.models import AuditEvent, JobLogLine
    from jobs.services import submit_job

    checked = run(spec)
    job = submit_job(
        user,
        spec,
        "alice",
        checked.source_session,
        target_session=checked.target_session,
        notes=checked.notes,
    )

    for model in (TransferJob, JobLogLine, AuditEvent):
        for row in model.objects.values():
            assert "alice-pw" not in repr(row) and "bob-pw" not in repr(row)
    for path in job.workdir.rglob("*"):
        if path.is_file():
            assert "alice-pw" not in path.read_text(errors="replace")


def test_failed_check_drops_target_token_without_logging_it_out(
    spec, omero, reachable, archive_root
):
    # Logging out a token login would end the user's OMERO.web session.
    omero.refuse_users.add("alice")

    with pytest.raises(PreflightFailed):
        run(spec, target=credentials("token", "", "", TOKEN))

    logouts = [d for d, args in omero.calls if args == ["logout"]]
    target_dir = next(d for d, args in omero.calls if TOKEN in args)
    assert target_dir not in logouts
    assert leftovers(archive_root) == []


def test_space_counts_archives_waiting_to_unpack(
    spec, omero, reachable, job, monkeypatch
):
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: type("U", (), {"free": 10_000})
    )
    omero.usage = CommandResult(0, "3000\n")  # needs 9000
    TransferJob.objects.filter(pk=job.pk).update(
        status="awaiting_target_login", archive_size_bytes=4500
    )  # unpack extracts the zip next to it: 4500 more

    with pytest.raises(PreflightFailed):
        run(spec)


def test_space_reserves_uncompressed_size_for_unpack(
    spec, omero, reachable, job, monkeypatch
):
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: type("U", (), {"free": 10_000})
    )
    omero.usage = CommandResult(0, "1000\n")  # needs 3000
    TransferJob.objects.filter(pk=job.pk).update(
        status="awaiting_target_login", archive_size_bytes=1000, estimated_bytes=8000
    )  # a 1000-byte zip of 8000 bytes of files: unpack writes ~8000

    with pytest.raises(PreflightFailed):
        run(spec)


def test_space_falls_back_to_archive_size_without_estimate(
    spec, omero, reachable, job, monkeypatch
):
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: type("U", (), {"free": 10_000})
    )
    omero.usage = CommandResult(0, "1000\n")  # needs 3000
    TransferJob.objects.filter(pk=job.pk).update(
        status="awaiting_target_login", archive_size_bytes=8000, estimated_bytes=None
    )

    with pytest.raises(PreflightFailed):
        run(spec)


@pytest.fixture
def clock(monkeypatch):
    """A fake time.monotonic for the preflight and the omero CLI."""
    now = [1000.0]
    fake = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(pf, "time", fake)
    monkeypatch.setattr("omero_transfer.cli.time", fake)
    return now


TOO_LONG = (
    "The checks took longer than 40 s. Try again, or transfer fewer objects at a time."
)


def test_deadline_passed_during_logins(spec, omero, reachable, archive_root, clock):
    def slow(args):
        clock[0] += 41  # the source login used up the whole budget
        omero.on_call = None

    omero.on_call = slow

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert caught.value.errors == {"__all__": TOO_LONG}
    assert omero.commands() == ["login", "logout"]  # the target never started
    assert leftovers(archive_root) == []


def test_deadline_passed_during_object_check(
    spec, omero, reachable, archive_root, clock
):
    def slow(args):
        if args[:2] == ["fs", "usage"]:
            clock[0] += 41

    omero.on_call = slow
    omero.usage = CommandResult(124, "", "omero timed out after 40 s")

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert caught.value.errors == {"__all__": TOO_LONG}
    # The source password login is still logged out after the deadline.
    assert omero.commands()[-1] == "logout"
    assert leftovers(archive_root) == []


def test_errors_within_the_deadline_stay_on_their_fields(spec, omero, reachable, clock):
    omero.refuse_users.add("alice")

    with pytest.raises(PreflightFailed) as caught:
        run(spec)

    assert set(caught.value.errors) == {"source_user"}
