# 3. OMERO credentials are not stored

Date: 2026-12-01

## Status

Accepted

## Context

The scripts log in to each server only when they need it: to the source before the pack, and to
the target after the pack. The web app checks both logins when the form is submitted, but a job
may wait in the queue, and the unpack may start hours later.

OMERO closes a session after 10 minutes without use by default (measured on OMERO 5.6). Keeping
passwords until they are needed would mean storing them on the server.

## Decision

The app never stores an OMERO password. It keeps only OMERO sessions.

- **Source:** the web process logs in once, when the form is submitted. The job keeps only the
  OMERO session, in its own `OMERO_SESSIONDIR` on the archive volume. While the job waits in the
  queue, the scheduler touches the session every 2 minutes. If two touches in a row fail, the job
  fails and asks the user to submit it again.
- **Target:** the target login is always a session token, on one of our servers
  ([ADR 0005](0005-one-way-into-our-servers.md)). The job keeps the session from the form, and
  the scheduler touches it every 2 minutes while the job is queued and packing. After the pack,
  the unpack starts with it. If it closed anyway, the job waits in a new state,
  `awaiting_target_login`, until the user logs in to the target again on the job page.
  (Amended 2026-12-11; before, the user always logged in to the target again after the pack.)
- A password login is logged out after its pack or unpack, as in the scripts.
- An SSO token login is never logged out by the app. A token login joins the user's existing
  OMERO session, and logging out ends that session for everyone who joined it: the user's other
  jobs and their OMERO.web session (tested on OMERO 5.6). The scripts do log out; the app does
  not, because it can run several jobs with the same token. The session ends when the user logs
  out of OMERO.web or when it is idle for too long.

## Consequences

- No password is written anywhere. No password or token is written to the database, the queue
  or the logs.
- The OMERO session keys are kept on the archive volume, in the job's own directory (readable
  only by the app), and deleted with the archive. For a token login that key is the token itself.
  A key is useless once its session is closed; a token session stays open until the user logs out
  of OMERO.web or it is idle for too long.
- Usually the user enters the target token once, on the form. Keeping that session open also
  keeps the user's OMERO.web session open for as long as the pack runs. The user has to come back
  for the target login only if that session closed (for example, they logged out of OMERO.web).
  The scripts log in to the target only after the pack.
- There are 8 job states instead of the 7 in Jira.
- The password is passed with `omero login -w`, as in the scripts. While that command runs, other
  processes in the same container can see it in the process list. Only the app's own processes
  run there. Only a source login can be a password login.
- A source session can still be lost, for example if the OMERO server restarts while the job
  waits. The user then submits the job again.
