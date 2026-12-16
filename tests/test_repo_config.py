"""Guards on repository configuration that no other test exercises."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_compose_publishes_ports_on_localhost_only():
    # The local OMERO has root/omero and the web app runs with DEBUG on.
    compose = (ROOT / "compose.yaml").read_text()
    published = re.findall(r'^\s*-\s*"([^"]+:\d+)"\s*$', compose, re.MULTILINE)

    assert published
    assert all(port.startswith("127.0.0.1:") for port in published), published


def test_ci_installs_exactly_what_the_lockfile_pins():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()

    assert "uv sync --locked" in ci


def test_ci_actions_are_pinned_to_commit_shas():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    actions = re.findall(r"uses:\s*(\S+)", ci)

    assert actions
    assert all(re.search(r"@[0-9a-f]{40}$", action) for action in actions), actions


def _release():
    import yaml

    return yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())


def test_release_actions_are_pinned_to_commit_shas():
    steps = _release()["jobs"]["release"]["steps"]
    actions = [step["uses"] for step in steps if "uses" in step]

    assert actions
    assert all(re.search(r"@[0-9a-f]{40}$", action) for action in actions), actions


def test_release_pushes_only_the_versioned_amd64_app_image():
    # Deployments pin vX.Y.Z; a moving :latest is how other images got
    # overwritten by accident.
    steps = _release()["jobs"]["release"]["steps"]
    [build] = [s for s in steps if s.get("uses", "").startswith("docker/build-push")]

    assert build["with"]["target"] == "app"
    assert build["with"]["platforms"] == "linux/amd64"
    assert build["with"]["push"] is True
    assert build["with"]["tags"] == (
        "ghcr.io/scilifelabdatacentre/omero-transfer:${{ github.ref_name }}"
    )
    assert ":latest" not in (ROOT / ".github/workflows/release.yml").read_text()


def test_release_publishes_the_image_before_the_release():
    # A GitHub release must never point at a version that has no image.
    names = [s.get("name", "") for s in _release()["jobs"]["release"]["steps"]]

    assert names.index("Push the image") < names.index("Create the release")


def test_release_may_write_packages():
    assert _release()["permissions"] == {"contents": "write", "packages": "write"}


def test_dockerignore_keeps_env_files_out_of_the_image():
    ignored = (ROOT / ".dockerignore").read_text().splitlines()

    assert ".env" in ignored
    assert "*.env" in ignored


def _compose():
    import yaml

    return yaml.safe_load((ROOT / "compose.yaml").read_text())


def test_compose_has_web_worker_scheduler_broker_and_database():
    services = _compose()["services"]

    assert {"web", "worker", "scheduler", "redis", "db"} <= services.keys()


def test_compose_shares_one_archive_volume():
    services = _compose()["services"]

    for name in ("web", "worker", "scheduler"):
        assert "archives:/archives" in services[name]["volumes"], name


def test_compose_redis_is_internal_and_keeps_nothing_on_disk():
    redis = _compose()["services"]["redis"]

    assert "ports" not in redis
    assert "--save" in redis["command"] and "--appendonly" in redis["command"]


def test_worker_count_is_the_concurrency_limit():
    worker = _compose()["services"]["worker"]

    assert worker["deploy"]["replicas"] == "${TRANSFER_WORKERS:-1}"
    assert worker["command"] == ["python", "manage.py", "rqworker", "transfers"]


def test_dockerfile_runs_several_gunicorn_processes():
    # Preflights run inside requests; one process with 4 threads let four of
    # them block every other page, including /healthz.
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert re.search(r"^ENV WEB_CONCURRENCY=([2-9]|\d{2,})$", dockerfile, re.MULTILINE)
    assert '"--threads", "4"' in dockerfile
    assert '"--timeout", "60"' in dockerfile


def test_long_running_services_restart_after_a_crash():
    # The scheduler died once on a DB error and stayed down; nothing kept
    # waiting sessions alive after that.
    services = _compose()["services"]
    for name in ("web", "worker", "scheduler", "redis", "db"):
        assert services[name].get("restart") == "unless-stopped", name


def test_up_does_not_start_the_integration_tests():
    # `docker compose --profile omero up` is how docs/web-app.md starts the app.
    test = _compose()["services"]["test"]
    assert "omero" not in test["profiles"]
