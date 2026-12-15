"""Keeping secrets out of anything shown to people (common.sh user_label)."""

import re
from collections.abc import Iterable

# An SSO session token used as the username is a 36-character UUID.
_SESSION_TOKEN = re.compile(r"^[0-9a-fA-F-]{36}$")
TOKEN_LABEL = "(session token)"


def user_label(user: str) -> str:
    """The username as it may be displayed: a session token is never shown."""
    return TOKEN_LABEL if _SESSION_TOKEN.fullmatch(user) else user


_HEX = "[0-9a-fA-F]"
_ANY_SESSION_TOKEN = re.compile(rf"\b{_HEX}{{8}}-(?:{_HEX}{{4}}-){{3}}{_HEX}{{12}}\b")


def mask(text: str, secrets: Iterable[str] = ()) -> str:
    """``text`` with each given secret shown as ``***`` and session tokens hidden.

    Use it on everything that reaches a log, an error message or a page.
    """
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return _ANY_SESSION_TOKEN.sub(TOKEN_LABEL, text)
