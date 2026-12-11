# syntax=docker/dockerfile:1
# linux/amd64 only: zeroc-ice 3.6.5 has a Linux wheel for x86_64 and nothing else.
# hadolint ignore=DL3029
FROM --platform=linux/amd64 python:3.12-slim-bookworm AS app

# unpack runs `omero import`, which is the Java importer.
# The bookworm tag already pins the distro; apt versions vanish after updates.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-17-jre-headless \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONWARNINGS="ignore::SyntaxWarning" \
    OMERO_USERDIR=/opt/omero-user

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --group web

# omero refuses to run as root, so everything from here on runs as app (1000).
# /archives exists here so a fresh named volume mounted on it is owned by app.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /opt/omero-user /archives \
    && chown app /opt/omero-user /archives
# Numeric, so Kubernetes runAsNonRoot can verify it.
USER 1000

# Download the OMERO.java importer jars at build time, not on the first unpack.
RUN omero import --fetch-jars 5.6.14

COPY . .

# The admin's styles and icons, served by WhiteNoise. Collected as root, so the
# app can read them but not change them.
USER 0
RUN DJANGO_DEBUG=1 python manage.py collectstatic --noinput
USER 1000

EXPOSE 8000
# gunicorn reads WEB_CONCURRENCY as --workers: a few slow preflights then
# cannot block the job pages and /healthz. With --threads, --timeout only
# restarts a worker process that stopped responding; it does not limit a
# request. TRANSFER_PREFLIGHT_SECONDS does that.
ENV WEB_CONCURRENCY=3
CMD ["gunicorn", "webapp.wsgi", "--bind", "0.0.0.0:8000", "--timeout", "60", "--threads", "4"]

# Tests inside Compose (integration tests need Java and the OMERO network).
FROM app AS test
USER 0
RUN uv sync --frozen --group web --group dev
USER 1000
