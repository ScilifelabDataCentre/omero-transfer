# Web app

The web app does the same transfer as the scripts, from a browser. It runs on a server that can
reach both OMERO servers, so users install nothing. The scripts in `scripts/` still work and are
unchanged.

It moves data one way only: from another OMERO server into ours, the National OMERO Resource
(NOR) ([ADR 0005](architecture/0005-one-way-into-our-servers.md)).

```
browser -> web (Django) -> queue (Redis) -> worker: pack -> archive volume -> worker: unpack
```

## What a user does

1. Log in to the app.
2. **New transfer**: pick the source server (another platform) and the target server (ours)
   from the lists. Log in to the source with a username and password, or an SSO session token;
   log in to the target with a session token only. Give the group on each side, the object
   (`Dataset:1`, `Image:19-25`, `Dataset:1,4,7`) and whether to merge into an existing container.
3. The app checks everything before it queues the job. Each problem is shown next to its field:
   - both servers can be reached;
   - both logins work;
   - the group exists and the user is a member;
   - the session is in the requested group;
   - every object exists and can be read;
   - Plates and Screens get a warning;
   - the estimated archive size fits on the archive volume.
4. **Transfers** lists the user's jobs: **Ongoing** (running, or waiting for the user, who is
   shown first) and, collapsed, **Finished** (the latest 50, with a link to show all). Each row
   shows the status and the next step (for a queued job, how many jobs are ahead of it), and
   the list updates by itself. Clicking a job opens its page: the status, the log (secrets
   masked), when each stage started and ended, and during the pack a progress bar measured
   against the size estimate.
5. After the pack, the worker runs `scripts/fix_archive.py`, as `scripts/unpack.sh` does: if
   omero-cli-transfer packed files under a repeated folder, it moves them back. An archive it
   cannot repair fails the job and is kept for a maintainer.
   When the archive is ready, the unpack starts with the target login from the form. The
   scheduler keeps that session open during the pack; if it closed anyway (for example, the user
   logged out of OMERO.web), the job waits for the user to paste a new session token.
6. After the unpack: a link to the new container in OMERO.web, and a checklist. The user checks
   the result and confirms; the archive is then deleted.
   The archive is a `.zip` file, as in the example settings of the scripts.
7. If the unpack fails, **Retry unpack with the existing archive** unpacks the same archive
   again, with the earlier target login if it is still open, otherwise after asking for a new
   one. There is no new pack.
8. Users with an email address on their account get an email when a job needs them (a target
   login, checking the result), when it fails, and a day before its archive is deleted.

Job states:

```
queued -> packing -> awaiting_target_login -> unpacking -> awaiting_verification -> completed
   any of the first four -> failed or cancelled;   failed (archive kept) -> awaiting_target_login
```

`awaiting_target_login` is an extra state that Jira does not list; see
[ADR 0003](architecture/0003-omero-credentials-are-not-stored.md).

## Run it locally

Trying it for the first time? Follow [Try the web app on your computer](try-the-web-app.md).

You need Docker with Compose.

```bash
docker compose --profile omero up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

Open <http://localhost:8000> and log in. Then click the **Admin** tab (shown only to staff
accounts, such as the one `createsuperuser` makes):

- **Omero servers**: add each server users may pick. The **host** can carry a prefix such as
  `ssl://omero.example.org`; the **port** is used only when there is no prefix. **OMERO.web URL** is the
  OMERO.web address, used for the link to the new container. Tick **Ours (receives data)** on our
  own servers: they are offered only as the target, all others only as the source. To test with
  the one local OMERO, add it twice, once ticked and once not.
- **Users**: add an account for each person who may use the app, with an email address so the
  app can tell them when a transfer needs them.
- **Transfer jobs**: search by job number, object or owner, and filter by status, owner,
  target or **waiting for the user**. A superuser can also **Cancel selected transfers**,
  **Mark stuck transfers as failed** (packing or unpacking with no worker running them), and
  open **Storage and health**: free space on the archive volume, the space set aside for
  transfers in progress, the largest archives, and the state of the scheduler and workers.

`--profile omero` also starts a local OMERO 5.6 server (`omero-server`, root password `omero`)
for testing. Leave it out to use real servers.

## Services

| Service | What it does |
|---|---|
| `web` | The pages. Logs in to OMERO when a user submits the form. |
| `worker` | Runs pack and unpack, one job at a time per worker. |
| `scheduler` | Keeps waiting sessions alive, notices lost jobs, deletes old archives (after a reminder email a day before) and abandoned login folders. Its health check, `python manage.py health`, fails when the database or Redis is unreachable, the scheduler has not run a round lately, or no worker listens. |
| `redis` | The job queue, kept in memory only. If it loses its data, the scheduler requeues waiting jobs. |
| `db` | PostgreSQL: users, servers, jobs, job logs, audit log. |

Archives and each job's OMERO session directory live on the `archives` volume, shared by `web`,
`worker` and `scheduler`.

## Settings

All settings come from environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `DJANGO_SECRET_KEY` | none | Required unless `DJANGO_DEBUG=1`. |
| `DJANGO_DEBUG` | off | `1` only for local development. |
| `DJANGO_ALLOWED_HOSTS` | empty | Comma-separated host names of the app. |
| `DJANGO_HTTPS` | off | `1` behind an HTTPS proxy: redirects to HTTPS, secure cookies, HSTS for an hour, and trusts the proxy's `X-Forwarded-Proto`. |
| `DJANGO_SCRIPT_NAME` | empty | Path the app is served under, such as `/transfer`, when the proxy strips it. Links, redirects and static files get it back, and both cookies are limited to it. |
| `DATABASE_URL` | none | PostgreSQL URL. Required unless `DJANGO_DEBUG=1`, which falls back to a SQLite file. |
| `DJANGO_LOG_LEVEL` | `INFO` | Level of the log written to standard output. |
| `REDIS_URL` | `redis://localhost:6379/0` | Queue, and the cache that counts failed logins. |
| `EMAIL_HOST` | empty | SMTP server for notifications. Empty turns emails off (with `DJANGO_DEBUG=1` they are printed to the console instead). |
| `EMAIL_PORT` | `25` | SMTP port. |
| `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | empty | SMTP login, if the server needs one. |
| `EMAIL_USE_TLS` | `1` | `0` to send without STARTTLS. |
| `DEFAULT_FROM_EMAIL` | `SciLifeLab OMERO data transfer <noreply@scilifelab.se>` | Sender of the notifications. |
| `TRANSFER_SITE_URL` | `http://localhost:8000` | The app's address, for the links in emails, including `DJANGO_SCRIPT_NAME` (for example `https://omero.scilifelab.se/transfer`). |
| `TRANSFER_ARCHIVE_ROOT` | `/archives` | Archive volume. |
| `TRANSFER_WORKERS` | `1` | Compose only: number of workers, which is how many transfers run at once. Size it with the archive volume. |
| `TRANSFER_RETENTION_DAYS` | `7` | An archive is deleted after this many days without a target login, without a confirmation, or after a failure. |
| `TRANSFER_JOB_TIMEOUT_SECONDS` | `172800` | A pack or unpack that runs longer is stopped. |
| `TRANSFER_KEEPALIVE_SECONDS` | `120` | How often waiting OMERO sessions are touched. Keep twice this under the OMERO idle timeout (600 s by default). |
| `TRANSFER_PREFLIGHT_SECONDS` | `40` | Time allowed for the checks run when a transfer is submitted. Keep this plus 10 s under the proxy's read timeout. |
| `WEB_CONCURRENCY` | `3` | Number of gunicorn processes, each with 4 threads. |
| `OMERO_SITE_URL` | `https://omero.scilifelab.se/` | "About SciLifeLab OMERO" link in the page footer. |
| `OMERO_DOCS_URL` | `https://omero.scilifelab.se/docs/` | "Documentation" link in the page footer. |

## Before running it anywhere but your own computer

- Set `DJANGO_DEBUG` off and a long random `DJANGO_SECRET_KEY`. With debug on, an unexpected
  error page can show local variables, including a password.
- Serve it over HTTPS only and set `DJANGO_HTTPS=1`. That turns on what
  `python manage.py check --deploy` asks for: `SECURE_HSTS_SECONDS`, `SECURE_SSL_REDIRECT`,
  `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`. The proxy in front must set
  `X-Forwarded-Proto`.
- Set the proxy's read timeout above `TRANSFER_PREFLIGHT_SECONDS` plus 10 s (50 s with the
  defaults). The checks for a new transfer run inside the request; a proxy that gives up first
  shows the user an error while the job is still created. Posting the same form again then
  leads to that job instead of a second one.
- Set `EMAIL_HOST` and `TRANSFER_SITE_URL` so users hear when a transfer needs them.
- Watch the scheduler's health check (`docker compose ps` shows it as unhealthy), or run
  `python manage.py health` from your monitoring.
- After 5 failed logins for one username, logins as that user are refused for 15 minutes.
- Run `migrate` after each new release (in the cluster, Argo CD does it; see below).
- `/healthz` answers `ok` to any host over plain HTTP, before the host check, the HTTPS
  redirect and the login, so probes can use the pod IP. The app's cookies are called
  `transfer_sessionid` and `transfer_csrftoken`, so they never clash with OMERO.web's on the
  same host.

## Deploying to Kubernetes

The cluster runs the image `ghcr.io/scilifelabdatacentre/omero-transfer:vX.Y.Z`. Pushing a tag
`vX.Y.Z` that matches the version in `pyproject.toml` runs `.github/workflows/release.yml`, which
builds the Dockerfile's `app` target for linux/amd64, pushes it under that tag only (never
`:latest`), and creates the GitHub release.

An Argo CD Application in ddls-k8s-gitops renders [`deploy.jsonnet`](../deploy.jsonnet) with
these top-level arguments:

| Argument | Example | Meaning |
|---|---|---|
| `app` | `transfer-staging` | Prefix of every resource name. |
| `hostname` | `omero-staging.c3se.chalmers.se` | Public host of the HTTPRoute. |
| `subPath` | `transfer` | Path the app is served under, without slashes. |
| `gateway` | `omero-staging-gateway` | Gateway in the `gateway` namespace (listener `https`, or `gatewaySection`). |
| `imageTag` | `v0.2.0` | Release to run. |

Optional: `gatewaySection` (`https`), `image`, `storageClass` (`cinder-nova`), `archiveSize`
(`500Gi`), `databaseSize` (`5Gi`), `workerTerminationGracePeriodSeconds` (`173100`).

The worker's shutdown grace period allows the default 48-hour transfer timeout plus five
minutes for cleanup. If `TRANSFER_JOB_TIMEOUT_SECONDS` is increased, also increase
`workerTerminationGracePeriodSeconds` above it to leave time for cleanup. A worker rollout can
wait for an active transfer to finish (the worker Deployment's progress deadline is 10 minutes
longer, so Argo CD shows it as progressing, not degraded); node shutdowns with shorter enforced
deadlines may still interrupt it.

It renders:

- `web`, `worker` (1 replica: one transfer at a time) and `scheduler` (liveness:
  `python manage.py health`). All three mount the `archives` volume (ReadWriteOnce) at
  `/archives`, use pod affinity to stay on its node, and use the Recreate strategy so the old pod
  lets go of the volume first.
- `redis` (memory only) and `postgres` (its own volume), each with a Service.
- An HTTPRoute for `https://<hostname>/<subPath>` that strips the prefix before the request
  reaches `web`, with a 90 s request timeout.
- A `migrate` Job that Argo CD runs on every sync, after the database is up and before the new
  app pods start (sync waves 0, 1 and 2).

The jsonnet sets `DJANGO_SCRIPT_NAME`, `REDIS_URL` and `TRANSFER_ARCHIVE_ROOT`. Everything else
comes from two objects that ddls-k8s-gitops provides in the same namespace:

| Object | Keys |
|---|---|
| ConfigMap `<app>-config` | `DJANGO_HTTPS=1`, `DJANGO_ALLOWED_HOSTS`, `TRANSFER_SITE_URL`, `OMERO_SITE_URL`, `OMERO_DOCS_URL`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL` |
| Secret `<app>-secrets` (a SealedSecret) | `DJANGO_SECRET_KEY`, `DATABASE_URL` (`postgres://transfer:<password>@<app>-postgres:5432/transfer`), `POSTGRES_PASSWORD`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` |

## Tests

```bash
uv run --group web --group dev pytest -q                          # unit tests
docker compose --profile omero run --rm --build test              # against the local OMERO
```

## Open questions

- Which identity provider the app should use instead of local accounts
  ([ADR 0002](architecture/0002-app-login-with-local-accounts.md)).
- Which wording of the after-transfer checklist is authoritative. The app uses
  `scripts/transfer.sh`; this README and `docs/reference.md` say it differently. Change it in
  `jobs/checklist.py` only.
