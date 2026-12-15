"""The shared backend contract, against real PostgreSQL and Redis."""

from tests.contract import BackendContract


class TestRealBackends(BackendContract):
    """``backend`` comes from tests/integration/conftest.py, parametrised."""
