# 4. Log in first, then select the group

Date: 2026-12-01

## Status

Accepted

## Context

`scripts/common.sh` logs in with the group in the same command (`omero login -g <group>`). When
the group does not exist, or the user is not a member, that command fails with the same message
as a wrong password.

The web form must show each problem next to its own field (Jira NOR-821, user flow step 3).

## Decision

The web app logs in without `-g`, then switches group with `omero sessions group <group>`, then
reads the session's group back and compares it with the one requested. Each step has its own
error:

| Step fails | Shown next to |
|---|---|
| Login | username or token |
| The group does not exist | group |
| The user is not a member of the group | group |
| The session is in another group | group |

## Consequences

- Users see which value is wrong.
- The web app does this one step differently from `common.sh`. The scripts are unchanged.
- One more `omero` command for each login, which takes about a second.
