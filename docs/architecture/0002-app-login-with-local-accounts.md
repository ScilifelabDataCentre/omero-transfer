# 2. App login with local accounts, for now

Date: 2026-12-01

## Status

Accepted

## Context

Users must log in to the app (Jira NOR-821, user flow step 1). Which identity provider the app
should use has not been decided yet.

## Decision

Use Django's own accounts for the first version. An administrator creates each account in the
admin pages.

- Every page needs a login (`LoginRequiredMiddleware`); only the login page and `/healthz` do not.
- There is no self sign-up and no password reset by email.
- Each user sees only their own jobs.

## Consequences

- Works with no outside service, so it runs anywhere, including locally.
- Someone must create and remove accounts by hand.
- Moving to an identity provider later means changing the login only: jobs are linked to a
  Django user, which an identity provider would also create.
- The app login is separate from the OMERO logins. Users still give OMERO credentials for each
  transfer ([ADR 0003](0003-omero-credentials-are-not-stored.md)).
