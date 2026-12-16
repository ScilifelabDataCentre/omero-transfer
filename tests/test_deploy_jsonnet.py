"""deploy.jsonnet, rendered the way Argo CD does it from ddls-k8s-gitops."""

import json
import re
from pathlib import Path

import _gojsonnet
import pytest

ROOT = Path(__file__).resolve().parent.parent
STAGING = {
    "app": "transfer-staging",
    "hostname": "omero-staging.c3se.chalmers.se",
    "subPath": "transfer",
    "gateway": "omero-staging-gateway",
    "imageTag": "v0.2.0",
}
IMAGE = "ghcr.io/scilifelabdatacentre/omero-transfer:v0.2.0"
ARCHIVE_USERS = ("web", "worker", "scheduler")


def render(**tlas: str) -> dict:
    out = _gojsonnet.evaluate_file(
        str(ROOT / "deploy.jsonnet"), tla_vars={**STAGING, **tlas}
    )
    return {(r["kind"], r["metadata"]["name"]): r for r in json.loads(out)}


@pytest.fixture(scope="module")
def resources() -> dict:
    return render()


def deployment(resources, part):
    return resources[("Deployment", f"transfer-staging-{part}")]


def pod(resources, part):
    return deployment(resources, part)["spec"]["template"]["spec"]


def container(resources, part):
    [only] = pod(resources, part)["containers"]
    return only


def wave(resource) -> int:
    annotations = resource["metadata"].get("annotations", {})
    return int(annotations.get("argocd.argoproj.io/sync-wave", "0"))


def test_renders_every_resource(resources):
    assert set(resources) == {
        ("Deployment", "transfer-staging-web"),
        ("Deployment", "transfer-staging-worker"),
        ("Deployment", "transfer-staging-scheduler"),
        ("Deployment", "transfer-staging-redis"),
        ("Deployment", "transfer-staging-postgres"),
        ("Service", "transfer-staging-web"),
        ("Service", "transfer-staging-redis"),
        ("Service", "transfer-staging-postgres"),
        ("PersistentVolumeClaim", "transfer-staging-archives"),
        ("PersistentVolumeClaim", "transfer-staging-postgres"),
        ("HTTPRoute", "transfer-staging"),
        ("Job", "transfer-staging-migrate"),
    }


def test_prod_renders_with_its_own_names_and_host():
    prod = render(
        app="transfer-prod",
        hostname="omero.scilifelab.se",
        gateway="omero-prod-gateway",
    )

    route = prod[("HTTPRoute", "transfer-prod")]
    assert route["spec"]["hostnames"] == ["omero.scilifelab.se"]
    assert route["spec"]["parentRefs"][0]["name"] == "omero-prod-gateway"


@pytest.mark.parametrize("part", ARCHIVE_USERS)
def test_archive_users_share_one_volume_on_one_node(resources, part):
    spec = pod(resources, part)
    labels = deployment(resources, part)["spec"]["template"]["metadata"]["labels"]
    [term] = spec["affinity"]["podAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]

    assert spec["volumes"] == [
        {
            "name": "archives",
            "persistentVolumeClaim": {"claimName": "transfer-staging-archives"},
        }
    ]
    assert {"name": "archives", "mountPath": "/archives"} in container(resources, part)[
        "volumeMounts"
    ]
    assert term["topologyKey"] == "kubernetes.io/hostname"
    assert term["labelSelector"]["matchLabels"].items() <= labels.items()


@pytest.mark.parametrize("part", (*ARCHIVE_USERS, "postgres"))
def test_volume_users_release_it_before_a_new_pod_starts(resources, part):
    assert deployment(resources, part)["spec"]["strategy"] == {"type": "Recreate"}


@pytest.mark.parametrize("part", ARCHIVE_USERS)
def test_archive_users_run_as_the_image_user_and_can_write_the_volume(resources, part):
    context = pod(resources, part)["securityContext"]

    assert context["runAsNonRoot"] is True
    assert context["runAsUser"] == 1000
    assert context["fsGroup"] == 1000
    # A recursive chown of 500Gi on every start would take minutes.
    assert context["fsGroupChangePolicy"] == "OnRootMismatch"


@pytest.mark.parametrize("part", (*ARCHIVE_USERS, "migrate"))
def test_app_containers_get_the_image_tag_and_the_environment(resources, part):
    if part == "migrate":
        [app] = resources[("Job", "transfer-staging-migrate")]["spec"]["template"][
            "spec"
        ]["containers"]
    else:
        app = container(resources, part)
    env = {e["name"]: e["value"] for e in app["env"]}

    assert app["image"] == IMAGE
    assert app["envFrom"] == [
        {"configMapRef": {"name": "transfer-staging-config"}},
        {"secretRef": {"name": "transfer-staging-secrets"}},
    ]
    assert env == {
        "DJANGO_SCRIPT_NAME": "/transfer",
        "REDIS_URL": "redis://transfer-staging-redis:6379/0",
        "TRANSFER_ARCHIVE_ROOT": "/archives",
    }


def test_web_serves_gunicorn_on_8000_with_health_probes(resources):
    web = container(resources, "web")
    service = resources[("Service", "transfer-staging-web")]

    assert "command" not in web  # the image's gunicorn CMD
    assert web["ports"] == [{"containerPort": 8000, "name": "http"}]
    for probe in ("readinessProbe", "livenessProbe"):
        assert web[probe]["httpGet"] == {"path": "/healthz", "port": 8000}
    assert service["spec"]["ports"][0]["port"] == 8000


def test_one_worker_runs_one_transfer_at_a_time(resources):
    assert deployment(resources, "worker")["spec"]["replicas"] == 1
    assert container(resources, "worker")["command"] == [
        "python",
        "manage.py",
        "rqworker",
        "transfers",
    ]


def test_worker_has_time_to_finish_a_transfer_on_shutdown(resources):
    assert pod(resources, "worker")["terminationGracePeriodSeconds"] == 172800 + 300
    for part in ("web", "scheduler", "redis", "postgres"):
        assert "terminationGracePeriodSeconds" not in pod(resources, part)


def test_worker_rollout_waits_out_the_grace_period(resources):
    grace = pod(resources, "worker")["terminationGracePeriodSeconds"]

    assert deployment(resources, "worker")["spec"]["progressDeadlineSeconds"] > grace


def test_worker_shutdown_grace_period_can_be_configured():
    out = _gojsonnet.evaluate_file(
        str(ROOT / "deploy.jsonnet"),
        tla_vars=STAGING,
        tla_codes={"workerTerminationGracePeriodSeconds": "259500"},
    )
    resources = {(r["kind"], r["metadata"]["name"]): r for r in json.loads(out)}
    assert pod(resources, "worker")["terminationGracePeriodSeconds"] == 259500
    assert deployment(resources, "worker")["spec"]["progressDeadlineSeconds"] > 259500


def test_scheduler_is_checked_with_manage_py_health(resources):
    scheduler = container(resources, "scheduler")

    assert deployment(resources, "scheduler")["spec"]["replicas"] == 1
    assert scheduler["command"] == ["python", "manage.py", "maintain"]
    assert scheduler["livenessProbe"]["exec"]["command"] == [
        "python",
        "manage.py",
        "health",
    ]


def test_redis_keeps_nothing_on_disk(resources):
    redis = container(resources, "redis")

    assert redis["args"] == ["--save", "", "--appendonly", "no"]
    assert "volumes" not in pod(resources, "redis")


def test_postgres_keeps_its_data_on_its_own_volume(resources):
    postgres = container(resources, "postgres")
    env = {e["name"]: e for e in postgres["env"]}

    assert env["POSTGRES_PASSWORD"]["valueFrom"] == {
        "secretKeyRef": {"name": "transfer-staging-secrets", "key": "POSTGRES_PASSWORD"}
    }
    assert env["POSTGRES_USER"]["value"] == env["POSTGRES_DB"]["value"] == "transfer"
    assert pod(resources, "postgres")["volumes"] == [
        {
            "name": "data",
            "persistentVolumeClaim": {"claimName": "transfer-staging-postgres"},
        }
    ]


@pytest.mark.parametrize(
    ("name", "size"),
    [("transfer-staging-archives", "500Gi"), ("transfer-staging-postgres", "5Gi")],
)
def test_volumes_are_single_node_cinder(resources, name, size):
    spec = resources[("PersistentVolumeClaim", name)]["spec"]

    assert spec["storageClassName"] == "cinder-nova"
    assert spec["accessModes"] == ["ReadWriteOnce"]
    assert spec["resources"]["requests"]["storage"] == size


def test_route_sends_the_prefix_to_web_and_strips_it(resources):
    route = resources[("HTTPRoute", "transfer-staging")]["spec"]
    [rule] = route["rules"]

    assert route["parentRefs"] == [
        {
            "name": "omero-staging-gateway",
            "namespace": "gateway",
            "sectionName": "https",
        }
    ]
    assert route["hostnames"] == ["omero-staging.c3se.chalmers.se"]
    assert rule["matches"] == [{"path": {"type": "PathPrefix", "value": "/transfer"}}]
    assert rule["filters"] == [
        {
            "type": "URLRewrite",
            "urlRewrite": {
                "path": {"type": "ReplacePrefixMatch", "replacePrefixMatch": "/"}
            },
        }
    ]
    assert rule["backendRefs"] == [{"name": "transfer-staging-web", "port": 8000}]


def test_route_waits_longer_than_the_new_transfer_checks(resources):
    # The checks run inside the request: up to 40 s plus a 10 s logout.
    [rule] = resources[("HTTPRoute", "transfer-staging")]["spec"]["rules"]
    seconds = int(re.fullmatch(r"(\d+)s", rule["timeouts"]["request"]).group(1))

    assert seconds >= 60


def test_migrations_run_on_every_sync_between_database_and_app(resources):
    job = resources[("Job", "transfer-staging-migrate")]
    annotations = job["metadata"]["annotations"]
    [migrate] = job["spec"]["template"]["spec"]["containers"]

    assert migrate["command"] == ["python", "manage.py", "migrate", "--noinput"]
    assert annotations["argocd.argoproj.io/hook"] == "Sync"
    assert annotations["argocd.argoproj.io/hook-delete-policy"] == "BeforeHookCreation"
    database = (
        resources[("Deployment", "transfer-staging-postgres")],
        resources[("Deployment", "transfer-staging-redis")],
    )
    assert all(wave(r) < wave(job) for r in database)
    assert all(wave(job) < wave(deployment(resources, p)) for p in ARCHIVE_USERS)


def test_each_volume_syncs_with_the_pods_that_use_it(resources):
    # WaitForFirstConsumer: a claim stays Pending, which Argo CD reports as
    # Progressing, until a pod uses it, so an earlier wave would never finish.
    archives = resources[("PersistentVolumeClaim", "transfer-staging-archives")]
    postgres = resources[("PersistentVolumeClaim", "transfer-staging-postgres")]

    assert wave(archives) == wave(deployment(resources, "web"))
    assert wave(postgres) == wave(deployment(resources, "postgres"))


def test_sub_path_with_a_slash_is_refused():
    with pytest.raises(RuntimeError, match="subPath"):
        render(subPath="/transfer")
