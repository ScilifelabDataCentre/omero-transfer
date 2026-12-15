"""DATABASE_URL is required outside debug, so no container falls back to SQLite."""

from tests.test_settings_https import run

ENGINE = (
    "import django; django.setup(); from django.conf import settings; "
    "print(settings.DATABASES['default']['ENGINE'])"
)


def test_database_url_required_without_debug():
    result = run(ENGINE, DATABASE_URL="")

    assert result.returncode != 0
    assert "DATABASE_URL must be set when DJANGO_DEBUG is not 1" in result.stderr


def test_debug_falls_back_to_sqlite():
    result = run(ENGINE, DATABASE_URL="", DJANGO_DEBUG="1")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "django.db.backends.sqlite3"


def test_database_url_is_used():
    result = run(ENGINE, DATABASE_URL="postgres://u:p@db:5432/transfer")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "django.db.backends.postgresql"
