from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError

MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60


def _key(username: str) -> str:
    return f"login-failures:{username.strip().lower()}"


class LimitedAuthenticationForm(AuthenticationForm):
    """The login form, refused for a while after too many wrong passwords.

    Counted per username, not per address: behind the ingress every request
    comes from the proxy.
    """

    def clean(self):
        username = self.cleaned_data.get("username") or ""
        key = _key(username)
        if username and cache.get(key, 0) >= MAX_FAILURES:
            raise ValidationError(
                "Too many failed logins. Try again in 15 minutes.", code="locked"
            )
        try:
            cleaned = super().clean()
        except ValidationError:
            if username:
                cache.add(key, 0, LOCK_SECONDS)
                cache.incr(key)
            raise
        cache.delete(key)
        return cleaned
