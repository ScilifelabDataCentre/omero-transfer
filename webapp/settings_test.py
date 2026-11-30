"""Settings for the test suite: a fixed, non-secret key and SQLite."""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only")

from .settings import *  # noqa: E402,F403
