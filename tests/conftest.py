import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _empty_cache():
    # The test cache lives in memory for the whole run; login counters and the
    # scheduler heartbeat must not leak from one test into the next.
    cache.clear()
    yield
    cache.clear()
