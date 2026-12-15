"""Served under /transfer on the OMERO host, next to OMERO.web.

The cluster's gateway strips /transfer before the request reaches gunicorn,
so the app only learns the prefix from DJANGO_SCRIPT_NAME. Each case runs the
real WSGI entry point in a subprocess: settings are read once per process,
and gunicorn sets Django up without a script prefix.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_HOST = "omero.scilifelab.se"
PROXIED = {"Host": PUBLIC_HOST, "X-Forwarded-Proto": "https"}

# Calls webapp.wsgi with each request from argv and prints the responses.
CLIENT = """
import io, json, sys
from webapp.wsgi import application

def call(path, headers):
    environ = {
        "REQUEST_METHOD": "GET", "PATH_INFO": path, "SCRIPT_NAME": "",
        "QUERY_STRING": "", "SERVER_NAME": "10.1.2.3", "SERVER_PORT": "8000",
        "SERVER_PROTOCOL": "HTTP/1.1", "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(), "wsgi.errors": sys.stderr,
        "wsgi.version": (1, 0), "wsgi.multithread": False,
        "wsgi.multiprocess": False, "wsgi.run_once": False,
    }
    for name, value in headers.items():
        environ["HTTP_" + name.upper().replace("-", "_")] = value
    out = {}
    def start_response(status, response_headers, exc_info=None):
        out["status"] = int(status.split()[0])
        out["headers"] = response_headers
    out["body"] = b"".join(application(environ, start_response)).decode()
    return out

print(json.dumps([call(path, headers) for path, headers in json.loads(sys.argv[1])]))
"""


def get(*requests: tuple[str, dict], **env: str) -> list[dict]:
    full_env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")},
        # The test settings swap Redis for an in-memory cache.
        "DJANGO_SETTINGS_MODULE": "webapp.settings_test",
        "DJANGO_SECRET_KEY": "x" * 60,
        "DJANGO_ALLOWED_HOSTS": PUBLIC_HOST,
        "DATABASE_URL": "sqlite://:memory:",
        **env,
    }
    result = subprocess.run(
        [sys.executable, "-c", CLIENT, json.dumps(requests)],
        cwd=ROOT,
        env=full_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def header(response: dict, name: str) -> list[str]:
    return [v for k, v in response["headers"] if k.lower() == name.lower()]


def test_links_and_static_files_start_with_the_prefix():
    [page] = get(("/accounts/login/", PROXIED), DJANGO_SCRIPT_NAME="/transfer")

    assert page["status"] == 200
    assert 'href="/transfer/static/jobs/app.css"' in page["body"]
    assert 'src="/transfer/static/jobs/img/scilifelab_omero_logo.svg"' in page["body"]


def test_login_redirect_keeps_the_prefix():
    [response] = get(("/jobs/new", PROXIED), DJANGO_SCRIPT_NAME="/transfer")

    assert response["status"] == 302
    assert header(response, "Location") == [
        "/transfer/accounts/login/?next=/transfer/jobs/new"
    ]


def test_https_redirect_keeps_the_prefix():
    [response] = get(
        ("/jobs/new", {"Host": PUBLIC_HOST}),
        DJANGO_SCRIPT_NAME="/transfer",
        DJANGO_HTTPS="1",
    )

    assert response["status"] == 301
    assert header(response, "Location") == [f"https://{PUBLIC_HOST}/transfer/jobs/new"]


def test_cookies_have_their_own_names_and_the_prefix_path():
    # OMERO.web on the same host uses sessionid and csrftoken on path /.
    [page] = get(
        ("/accounts/login/", PROXIED), DJANGO_SCRIPT_NAME="/transfer", DJANGO_HTTPS="1"
    )

    [cookie] = header(page, "Set-Cookie")
    assert cookie.strip().startswith("transfer_csrftoken=")
    assert "Path=/transfer" in cookie
    assert "Secure" in cookie


def test_session_cookie_settings_follow_the_prefix():
    code = (
        "import json, django; django.setup(); from django.conf import settings as s; "
        "print(json.dumps([s.FORCE_SCRIPT_NAME, s.SESSION_COOKIE_NAME, "
        "s.SESSION_COOKIE_PATH, s.CSRF_COOKIE_PATH]))"
    )
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")},
        "DJANGO_SETTINGS_MODULE": "webapp.settings_test",
    }
    values = {}
    for given in ("/transfer", "transfer/", ""):
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env={**env, "DJANGO_SCRIPT_NAME": given},
            capture_output=True,
            text=True,
            check=True,
        )
        values[given] = json.loads(result.stdout)

    assert values["/transfer"] == [
        "/transfer",
        "transfer_sessionid",
        "/transfer",
        "/transfer",
    ]
    assert values["transfer/"] == values["/transfer"]
    assert values[""] == [None, "transfer_sessionid", "/", "/"]


def test_without_a_prefix_paths_start_at_the_root():
    [page] = get(("/accounts/login/", PROXIED))

    assert 'href="/static/jobs/app.css"' in page["body"]


def test_probe_passes_with_https_and_the_public_host_only():
    # Kubernetes probes use plain HTTP and the pod IP as Host.
    [probe] = get(
        ("/healthz", {"Host": "10.1.2.3:8000"}),
        DJANGO_SCRIPT_NAME="/transfer",
        DJANGO_HTTPS="1",
    )

    assert probe["status"] == 200
    assert probe["body"] == "ok"


def test_other_pages_still_reject_unknown_hosts():
    [response] = get(
        ("/accounts/login/", {"Host": "10.1.2.3:8000", "X-Forwarded-Proto": "https"}),
        DJANGO_SCRIPT_NAME="/transfer",
        DJANGO_HTTPS="1",
    )

    assert response["status"] == 400
