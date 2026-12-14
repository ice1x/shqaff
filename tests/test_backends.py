"""Unit tests for the storage abstraction: the shared contract run against
backends that need no external service, plus the factory helpers."""

import uuid

import fakeredis
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shqaff.backends import (
    InMemoryBackend,
    RedisBackend,
    SQLAlchemyBackend,
    TaskBackend,
    TaskRecord,
    as_backend,
    create_backend,
    is_redis_url,
)
from shqaff.models import Base
from shqaff.status import TaskStatus
from tests.contract import BackendContract


class TestInMemoryBackend(BackendContract):
    @pytest.fixture
    def backend(self):
        return InMemoryBackend()


class TestSQLiteBackend(BackendContract):
    @pytest.fixture
    def backend(self, sqlite_session):
        return SQLAlchemyBackend(sqlite_session)


class TestFakeRedisBackend(BackendContract):
    @pytest.fixture
    def backend(self):
        client = fakeredis.FakeRedis(decode_responses=True)
        yield RedisBackend(client, prefix=f"t-{uuid.uuid4().hex}")
        client.flushall()


class TestFakeRedisBytesClient(BackendContract):
    """A client without ``decode_responses`` must work just the same."""

    @pytest.fixture
    def backend(self):
        client = fakeredis.FakeRedis()
        yield RedisBackend(client, prefix="bytes")
        client.flushall()


# -- redis specifics ----------------------------------------------------------


def test_redis_prefixes_isolate_queues():
    client = fakeredis.FakeRedis(decode_responses=True)
    one = RedisBackend(client, prefix="one")
    two = RedisBackend(client, prefix="two")

    one.create(task_name="t", consumer="c")

    assert one.count() == 1
    assert two.count() == 0
    assert two.claim_pending(10) == []
    assert all(key.startswith("one:") for key in client.keys("*"))


def test_redis_delete_removes_every_key_of_the_task():
    client = fakeredis.FakeRedis(decode_responses=True)
    backend = RedisBackend(client, prefix="q")
    task = backend.create(task_name="t", consumer="c", payload={"a": 1})

    backend.delete(task.id)

    assert client.exists(f"q:task:{task.id}") == 0
    assert client.zcard("q:ids") == 0
    assert client.zcard("q:status:pending") == 0


# -- record -------------------------------------------------------------------


def test_task_record_to_dict_contains_public_fields():
    record = TaskRecord(id=1, task_name="t", consumer="c", payload={"a": 1})
    data = record.to_dict()
    assert data["id"] == 1
    assert data["status"] == TaskStatus.PENDING.value
    assert data["payload"] == {"a": 1}
    assert set(data) >= {"retries", "max_retries", "error", "created_at"}


# -- factory ------------------------------------------------------------------


def test_create_backend_memory():
    assert isinstance(create_backend("memory://"), InMemoryBackend)


def test_create_backend_sqlite_initialises_schema(tmp_path):
    backend = create_backend(f"sqlite:///{tmp_path / 'q.sqlite'}")
    try:
        assert isinstance(backend, SQLAlchemyBackend)
        assert backend.create(task_name="t", consumer="c").id == 1
    finally:
        backend.close()


@pytest.mark.parametrize("url", ["redis://localhost:6379/0", "rediss://h:1/2"])
def test_create_backend_redis_does_not_connect_eagerly(url):
    backend = create_backend(url, init=False)
    assert isinstance(backend, RedisBackend)


def test_create_backend_redis_honours_prefix():
    backend = create_backend("redis://localhost:6379/0", init=False, prefix="jobs")
    assert backend.prefix == "jobs"


def test_create_backend_rejects_empty_url():
    with pytest.raises(ValueError):
        create_backend("")


def test_as_backend_passes_backends_through():
    backend = InMemoryBackend()
    assert as_backend(backend) is backend


def test_as_backend_wraps_a_sqlalchemy_session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        wrapped = as_backend(session)
        assert isinstance(wrapped, SQLAlchemyBackend)
        assert wrapped.session is session
    finally:
        session.close()
        engine.dispose()


def test_as_backend_rejects_other_objects():
    with pytest.raises(TypeError):
        as_backend(object())


def test_backend_is_a_context_manager():
    with InMemoryBackend() as backend:
        assert isinstance(backend, TaskBackend)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("redis://h:6379/0", True),
        ("rediss://h:6379/0", True),
        ("unix:///tmp/redis.sock", True),
        ("postgresql+psycopg2://u@h/db", False),
        ("sqlite://", False),
    ],
)
def test_is_redis_url(url, expected):
    assert is_redis_url(url) is expected
