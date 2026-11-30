"""Keeping secrets out of anything shown to people (common.sh user_label)."""

import re

# An SSO session token used as the username is a 36-character UUID.
_SESSION_TOKEN = re.compile(r"^[0-9a-fA-F-]{36}$")


def user_label(user: str) -> str:
    """The username as it may be displayed: a session token is never shown."""
    return "(session token)" if _SESSION_TOKEN.fullmatch(user) else user
