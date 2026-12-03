# 1. Background jobs with django-rq

Date: 2026-12-01

## Status

Accepted

## Context

A pack or unpack can run for hours, so it cannot run inside a web request. The web app needs a
background queue. Jira NOR-821 allows Celery or Django-RQ with Redis. Other apps in the
organisation use Celery.

The app has one kind of job, run by one queue, with no schedules, chains or result storage. It
must stay small and easy to maintain.

## Decision

Use django-rq (RQ) with Redis.

- One queue, `transfers`. Each worker runs one job at a time, so the number of workers is the
  number of transfers that run at once (`TRANSFER_WORKERS`).
- Redis keeps nothing on disk. PostgreSQL is the record of every job; a `maintain` command checks
  the two against each other: it requeues waiting jobs the queue lost, and fails jobs whose
  worker died.
- Periodic work (keeping sessions alive, deleting old archives) runs in a plain loop in the
  `maintain` command, not in a scheduler library.

## Consequences

- Fewer moving parts than Celery: no beat process, no result backend, no configuration module.
- It deviates from the Celery precedent, which is why this record exists.
- RQ forks a process per job. That suits long jobs that run an external `omero` command.
- If the app later needs retries with back-off, many queues or task chains, Celery would be the
  better fit.
