# 5. One way, into our servers

Date: 2026-12-02

## Status

Accepted

## Context

The service helps other imaging platforms move their data into the National OMERO Resource
(NOR). Data never needs to go the other way. Our servers are logged in to with a session token,
not a password (team meeting, 2026-12-02).

The scripts copy between any two servers, and take a password or a token on either side.

## Decision

- Each server in the admin list has a checkbox, **Ours (receives data)**. Ticked servers are
  offered only as the target; the others only as the source. A form that names any other server
  is refused.
- The target login is a session token only: in the new-transfer form and before the unpack.
- The source login is unchanged: a username and password, or a session token.

## Consequences

- Users cannot send data out of our servers with the app.
- No target password is sent to the app. A re-login before the unpack, needed only when the
  session from the form closed, means getting a new token from our OMERO.web.
- Token sessions are not logged out ([ADR 0003](0003-omero-credentials-are-not-stored.md)), so the
  target session ends when the user logs out of OMERO.web or it is idle for too long.
- The scripts are unchanged and still work both ways.
- To test with one local OMERO, the admin adds it twice: once ticked, once not.
