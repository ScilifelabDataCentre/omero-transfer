"""DJANGO_HTTPS=1 turns on the settings `check --deploy` asks for.

Settings are read once per process, so each case loads them in a subprocess.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAMES = [
    "SECURE_SSL_REDIRECT",
    "SESSION_COOKIE_SECURE",
    "CSRF_COOKIE_SECURE",
    "SECURE_HSTS_SECONDS",
    "SECURE_PROXY_SSL_HEADER",
    "SECURE_REDIRECT_EXEMPT",
]


def run(code: str, **env: str) -> subprocess.CompletedProcess:
    full_env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")},
        "DJANGO_SETTINGS_MODULE": "webapp.settings",
        "DJANGO_SECRET_KEY": "x" * 60,
        "DJANGO_ALLOWED_HOSTS": "transfer.example.org",
        "DATABASE_URL": "sqlite://:memory:",
        **env,
    }
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=full_env,
        capture_output=True,
        text=True,
        check=False,
    )


def load(**env: str) -> dict:
    code = (
        "import json, django; django.setup(); from django.conf import settings; "
        f"print(json.dumps({{n: getattr(settings, n) for n in {NAMES!r}}}))"
    )
    result = run(code, **env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_https_off_by_default():
    values = load()

    assert values["SECURE_SSL_REDIRECT"] is False
    assert values["SESSION_COOKIE_SECURE"] is False
    assert values["CSRF_COOKIE_SECURE"] is False
    assert values["SECURE_HSTS_SECONDS"] == 0
    assert values["SECURE_PROXY_SSL_HEADER"] is None


def test_https_switch_turns_everything_on():
    values = load(DJANGO_HTTPS="1")

    assert values["SECURE_SSL_REDIRECT"] is True
    assert values["SESSION_COOKIE_SECURE"] is True
    assert values["CSRF_COOKIE_SECURE"] is True
    assert values["SECURE_HSTS_SECONDS"] == 3600
    assert values["SECURE_PROXY_SSL_HEADER"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    # Probes are answered before the redirect; see test_script_name.py.
    assert values["SECURE_REDIRECT_EXEMPT"] == []


def test_deploy_check_has_no_https_warnings():
    code = (
        "import sys, django; django.setup(); from django.core.management import "
        "call_command; call_command('check', '--deploy', '--fail-level', 'ERROR')"
    )
    result = run(code, DJANGO_HTTPS="1")

    assert result.returncode == 0, result.stderr
    for warning_id in ("W004", "W008", "W012", "W016"):  # HSTS, SSL, 2 cookies
        assert f"security.{warning_id}" not in result.stderr + result.stdout
