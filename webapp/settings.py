"""Django settings for the OMERO transfer web application.

Every deployment-specific value comes from the environment, so the same image
runs locally under Compose and later in the cluster.
"""

import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.environ.get("DJANGO_DEBUG") == "1"

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY and not DEBUG:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is not 1"
    )

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",")
    if h.strip()
]

# Served under a path such as /transfer: the cluster's gateway strips it, so
# links, redirects, static files and cookies have to put it back.
_SCRIPT_NAME = os.environ.get("DJANGO_SCRIPT_NAME", "").strip("/")
FORCE_SCRIPT_NAME = f"/{_SCRIPT_NAME}" if _SCRIPT_NAME else None

# OMERO.web on the same host uses Django's default names on path /.
SESSION_COOKIE_NAME = "transfer_sessionid"
CSRF_COOKIE_NAME = "transfer_csrftoken"
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = FORCE_SCRIPT_NAME or "/"

# Behind an HTTPS proxy (the cluster's ingress): one switch for everything
# `check --deploy` asks for, so none is forgotten. /healthz is answered before
# the redirect (webapp.middleware).
if os.environ.get("DJANGO_HTTPS") == "1":
    SECURE_SSL_REDIRECT = True
    # The proxy says whether the browser used HTTPS; without this, every
    # request looks like HTTP and the redirect never ends.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 3600  # short until HTTPS is known to work everywhere

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_rq",
    "jobs",
]

MIDDLEWARE = [
    # First: probes must not meet ALLOWED_HOSTS, the HTTPS redirect or a login.
    "webapp.middleware.healthz",
    "django.middleware.security.SecurityMiddleware",
    # Serves the admin's styles and icons: gunicorn does not serve static files.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Every page needs a login, except the login page and /healthz (R31).
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "webapp.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "jobs.context_processors.transfer_nav",
            ],
        },
    },
]

WSGI_APPLICATION = "webapp.wsgi.application"

# Without this check a missing variable gives each container its own SQLite
# file: jobs are saved by web but never seen by the worker.
DATABASE_URL = os.environ.get("DATABASE_URL", "")
if not DATABASE_URL and not DEBUG:
    raise ImproperlyConfigured("DATABASE_URL must be set when DJANGO_DEBUG is not 1")

DATABASES = {
    "default": dj_database_url.parse(
        DATABASE_URL or f"sqlite:///{BASE_DIR / 'db.sqlite3'}"
    ),
}

_VALIDATORS = "django.contrib.auth.password_validation"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"{_VALIDATORS}.UserAttributeSimilarityValidator"},
    {"NAME": f"{_VALIDATORS}.MinimumLengthValidator"},
    {"NAME": f"{_VALIDATORS}.CommonPasswordValidator"},
    {"NAME": f"{_VALIDATORS}.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# Absolute: gunicorn sets Django up without a script prefix, and WhiteNoise
# reads (and Django caches) STATIC_URL before the first request.
STATIC_URL = f"{FORCE_SCRIPT_NAME or ''}/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"  # filled by collectstatic in the Dockerfile

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "job_list"
LOGOUT_REDIRECT_URL = "login"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Footer links to the SciLifeLab OMERO landing page and its documentation.
OMERO_SITE_URL = os.environ.get("OMERO_SITE_URL", "https://omero.scilifelab.se/")
OMERO_DOCS_URL = os.environ.get("OMERO_DOCS_URL", "https://omero.scilifelab.se/docs/")

# Transfers
TRANSFER_ARCHIVE_ROOT = Path(os.environ.get("TRANSFER_ARCHIVE_ROOT", "/archives"))
TRANSFER_JOB_TIMEOUT_SECONDS = int(
    os.environ.get("TRANSFER_JOB_TIMEOUT_SECONDS", "172800")
)
TRANSFER_RETENTION_DAYS = int(os.environ.get("TRANSFER_RETENTION_DAYS", "7"))
# The new-transfer checks run inside the request. This plus a 10 s logout
# must stay under the gateway's request timeout (90 s in deploy.jsonnet).
TRANSFER_PREFLIGHT_SECONDS = int(os.environ.get("TRANSFER_PREFLIGHT_SECONDS", "40"))
# Two failed touches in a row fail a waiting job, so 2 x this must stay
# under OMERO's 600 s idle timeout.
TRANSFER_KEEPALIVE_SECONDS = int(os.environ.get("TRANSFER_KEEPALIVE_SECONDS", "120"))

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
RQ_QUEUES = {
    "transfers": {
        "URL": REDIS_URL,
        "DEFAULT_TIMEOUT": TRANSFER_JOB_TIMEOUT_SECONDS,
    },
}
# Shared by web, worker and scheduler: the login limit and the scheduler's
# heartbeat must be seen by every process.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    },
}

# Everything goes to stdout, where Compose and Kubernetes collect it. Without
# this, with DEBUG off, Django sends an error only to mail_admins.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {
        "handlers": ["console"],
        "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO"),
    },
    "loggers": {
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
    },
}

# Email, for telling users when a transfer needs them. Off when EMAIL_HOST is
# empty; with DEBUG on, mails are printed instead.
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "25"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS") == "1"
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL", "SciLifeLab OMERO data transfer <noreply@scilifelab.se>"
)
if DEBUG and not EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
TRANSFER_NOTIFY = bool(EMAIL_HOST) or DEBUG
# Emails are sent by the worker and scheduler, which have no request to build
# links from.
TRANSFER_SITE_URL = os.environ.get("TRANSFER_SITE_URL", "http://localhost:8000")
