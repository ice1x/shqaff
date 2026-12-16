"""Unit tests for the periodic task scheduler (#8): the shared contract on
backends that need no service, the next-run arithmetic, the factory and the
run loop."""

import threading
import uuid
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from shqaff.backends import (
    InMemoryBackend,
    RedisBackend,
    SQLAlchemyBackend,
    TaskBackend,
    create_backend,
)
from shqaff.models import Base
from shqaff.scheduler import (
    InMemoryScheduler,
    RedisScheduler,
    SQLAlchemyScheduler,
    create_scheduler,
    next_run_after,
    run_scheduler,
)
from tests.scheduler_contract import T0, SchedulerContract


class TestInMemoryScheduler(SchedulerContract):
    @pytest.fixture
    def tasks(self):
        return InMemoryBackend()

    @pytest.fixture
    def scheduler(self, tasks):
        return InMemoryScheduler(tasks)


class TestSQLiteScheduler(SchedulerContract):
    @pytest.fixture
    def tasks(self, sqlite_session):
        return SQLAlchemyBackend(sqlite_session)

    @pytest.fixture
    def scheduler(self, tasks):
        return SQLAlchemyScheduler(tasks)


class TestFakeRedisScheduler(SchedulerContract):
    @pytest.fixture
    def client(self):
        client = fakeredis.FakeRedis(decode_responses=True)
        yield client
        client.flushall()

    @pytest.fixture
    def tasks(self, client):
        return RedisBackend(client, prefix=f"t-{uuid.uuid4().hex}")

    @pytest.fixture
    def scheduler(self, tasks):
        return RedisScheduler(tasks)


class TestFakeRedisBytesScheduler(TestFakeRedisScheduler):
    """A client without ``decode_responses`` must work just the same."""

    @pytest.fixture
    def client(self):
        client = fakeredis.FakeRedis()
        yield client
        client.flushall()


# -- next_run_after -----------------------------------------------------------


def test_next_run_after_examples():
    day = 86400.0
    assert next_run_after(T0, day, T0) == T0 + timedelta(days=1)
    assert next_run_after(T0, day, T0 + timedelta(hours=1)) == T0 + timedelta(days=1)
    assert next_run_after(T0, day, T0 + timedelta(days=1)) == T0 + timedelta(days=2)
    assert next_run_after(T0, day, T0 + timedelta(days=3, hours=5)) == T0 + timedelta(days=4)


@given(
    interval=st.floats(min_value=1, max_value=7 * 86400),
    lag=st.floats(min_value=0, max_value=365 * 86400),
)
def test_next_run_after_is_the_first_grid_point_after_now(interval, lag):
    now = T0 + timedelta(seconds=lag)
    nxt = next_run_after(T0, interval, now)

    assert nxt > now
    assert (nxt - now).total_seconds() <= interval + 1e-3
    steps = (nxt - T0).total_seconds() / interval
    assert abs(steps - round(steps)) < 1e-3


def test_next_run_after_rejects_a_bad_interval():
    with pytest.raises(ValueError):
        next_run_after(T0, 0, T0)


# -- create_scheduler -----------------------------------------------------------


def test_create_scheduler_picks_the_implementation(sqlite_session):
    assert isinstance(create_scheduler(InMemoryBackend()), InMemoryScheduler)
    assert isinstance(create_scheduler(SQLAlchemyBackend(sqlite_session)), SQLAlchemyScheduler)
    redis_backend = RedisBackend(fakeredis.FakeRedis(), prefix="p")
    assert isinstance(create_scheduler(redis_backend), RedisScheduler)


def test_create_scheduler_wraps_a_session(sqlite_session):
    sched = create_scheduler(sqlite_session)
    assert isinstance(sched, SQLAlchemyScheduler)
    assert sched.backend.session is sqlite_session


def test_create_scheduler_rejects_unknown_backends():
    class Custom(TaskBackend):  # a third-party backend
        def create(self, **kw): ...
        def get(self, task_id): ...
        def list(self, **kw): ...
        def count(self, **kw): ...
        def _write(self, task_id, fields): ...
        def delete(self, task_id): ...
        def claim_pending(self, batch_size=10, **kw): ...

    with pytest.raises(TypeError, match="Custom"):
        create_scheduler(Custom())
    with pytest.raises(TypeError):
        create_scheduler(42)


def test_redis_scheduler_shares_the_backend_prefix():
    client = fakeredis.FakeRedis(decode_responses=True)
    a = RedisScheduler(RedisBackend(client, prefix="a"))
    b = RedisScheduler(RedisBackend(client, prefix="b"))
    a.add("job", task_name="t", consumer="c", every=60, start_at=T0)

    assert b.get("job") is None
    assert b.tick(now=T0) == []
    assert len(a.tick(now=T0)) == 1


def test_sqlite_schedulers_on_two_sessions_enqueue_once(tmp_path):
    """Two schedulers on one database, ticking for the same moment: the
    compare-and-set on next_run_at lets only one of them enqueue."""
    engine = create_engine(f"sqlite:///{tmp_path/'s.sqlite'}")
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    one = SQLAlchemyScheduler(SQLAlchemyBackend(make()))
    two = SQLAlchemyScheduler(SQLAlchemyBackend(make()))
    one.add("job", task_name="t", consumer="c", every=60, start_at=T0)

    stale = two.get("job")  # two has read the old next_run_at
    assert stale.next_run_at == T0
    assert len(one.tick(now=T0)) == 1
    assert two.tick(now=T0) == []
    assert one.backend.count() == 1
    engine.dispose()


def test_backend_init_creates_the_schedule_table(tmp_path):
    backend = create_backend(f"sqlite:///{tmp_path/'init.sqlite'}")
    sched = create_scheduler(backend)
    sched.add("job", task_name="t", consumer="c", every=60, start_at=T0)
    assert len(sched.tick(now=T0)) == 1
    backend.close()


# -- run loop -----------------------------------------------------------------


def test_run_scheduler_ticks_until_stopped():
    tasks = InMemoryBackend()
    sched = InMemoryScheduler(tasks)
    sched.add("fast", task_name="t", consumer="c", every=0.05)
    stop = threading.Event()

    thread = threading.Thread(
        target=run_scheduler, args=(tasks,), kwargs={"tick": 0.01, "stop": stop}
    )
    thread.start()
    deadline = datetime.now(timezone.utc) + timedelta(seconds=5)
    while tasks.count() < 2 and datetime.now(timezone.utc) < deadline:
        stop.wait(0.01)
    stop.set()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert tasks.count() >= 2


def test_run_scheduler_max_ticks():
    tasks = InMemoryBackend()
    sched = InMemoryScheduler(tasks)
    sched.add("job", task_name="t", consumer="c", every=3600)
    assert run_scheduler(sched, tick=0, max_ticks=3) == 1
    assert tasks.count() == 1


def test_run_scheduler_survives_a_failing_tick(caplog):
    tasks = InMemoryBackend()
    sched = InMemoryScheduler(tasks)
    calls = []

    def flaky(now=None):
        calls.append(now)
        if len(calls) == 1:
            raise RuntimeError("database went away")
        return []

    sched.tick = flaky  # type: ignore[method-assign]
    run_scheduler(sched, tick=0, max_ticks=2)

    assert len(calls) == 2
    assert "database went away" in caplog.text


def test_tick_validates_the_tick_interval():
    with pytest.raises(ValueError):
        run_scheduler(InMemoryBackend(), tick=-1, max_ticks=1)


def test_in_memory_schedulers_share_the_backend_store():
    tasks = InMemoryBackend()
    InMemoryScheduler(tasks).add("job", task_name="t", consumer="c", every=60, start_at=T0)
    other = create_scheduler(tasks)
    assert other.get("job") is not None
    assert len(other.tick(now=T0)) == 1
    assert InMemoryScheduler(InMemoryBackend()).get("job") is None
