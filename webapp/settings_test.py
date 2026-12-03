"""Settings for the test suite: a fixed, non-secret key and SQLite."""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only")

from .settings import *  # noqa: E402,F403

# Nothing is collected for tests; WhiteNoise would warn about the missing folder.
STATIC_ROOT = None
