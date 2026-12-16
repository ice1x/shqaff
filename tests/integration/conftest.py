"""Fixtures for tests against real PostgreSQL and Redis.

Run them with the dedicated compose file, which starts both services and the
test runner::

    docker compose -f docker-compose.test.yml up --build \
        --abort-on-container-exit --exit-code-from tests

Outside that setup the tests skip unless ``SHQAFF_TEST_POSTGRES_URL`` and/or
``SHQAFF_TEST_REDIS_URL`` point at disposable servers: the PostgreSQL table is
truncated before every test.
"""

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from shqaff.backends import RedisBackend, SQLAlchemyBackend
from shqaff.models import Base

BACKENDS = ["postgres", "redis"]


def pytest_collection_modifyitems(items):
    here = os.path.dirname(__file__)
    for item in items:
        if str(item.fspath).startswith(here):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def postgres_url():
    url = os.getenv("SHQAFF_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("SHQAFF_TEST_POSTGRES_URL is not set")
    return url


@pytest.fixture(scope="session")
def redis_url():
    url = os.getenv("SHQAFF_TEST_REDIS_URL")
    if not url:
        pytest.skip("SHQAFF_TEST_REDIS_URL is not set")
    return url


@pytest.fixture(scope="session")
def pg_engine(postgres_url):
    engine = create_engine(postgres_url, pool_pre_ping=True, pool_size=10)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def pg_factory(pg_engine):
    """Make PostgreSQL backends on an emptied table, one session each."""
    with pg_engine.begin() as conn:
        conn.execute(text("TRUNCATE task_queue, task_schedule RESTART IDENTITY"))
    made = []

    def make():
        backend = SQLAlchemyBackend(sessionmaker(bind=pg_engine)())
        made.append(backend)
        return backend

    yield make
    for backend in made:
        backend.close()


@pytest.fixture
def redis_factory(redis_url):
    """Make Redis backends sharing one fresh key prefix, one client each."""
    prefix = f"shqaff-test-{uuid.uuid4().hex}"
    made = []

    def make():
        backend = RedisBackend.from_url(redis_url, prefix=prefix)
        made.append(backend)
        return backend

    yield make
    cleaner = make()
    keys = list(cleaner.client.scan_iter(f"{prefix}:*"))
    if keys:
        cleaner.client.delete(*keys)
    for backend in made:
        backend.close()


@pytest.fixture(params=BACKENDS)
def backend_factory(request):
    """A factory of backends that share storage, for each real service."""
    name = "pg_factory" if request.param == "postgres" else "redis_factory"
    return request.getfixturevalue(name)


@pytest.fixture
def backend(backend_factory):
    return backend_factory()
