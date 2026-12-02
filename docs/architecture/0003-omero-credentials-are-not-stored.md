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
- **Target:** after the pack, the job waits in a new state, `awaiting_target_login`, until the
  user logs in to the target again on the job page. The unpack then starts with that session.
  The target is always one of our servers, and its login is always a session token
  ([ADR 0005](0005-one-way-into-our-servers.md)).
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
- The user has to come back when the archive is ready. This matches the scripts, which also log
  in to the target only then.
- There are 8 job states instead of the 7 in Jira.
- The password is passed with `omero login -w`, as in the scripts. While that command runs, other
  processes in the same container can see it in the process list. Only the app's own processes
  run there. Only a source login can be a password login.
- A source session can still be lost, for example if the OMERO server restarts while the job
  waits. The user then submits the job again.
