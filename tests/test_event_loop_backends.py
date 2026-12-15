"""The event loop and producer run against any backend, not just a Session."""

import fakeredis
import pytest

from shqaff.backends import InMemoryBackend, RedisBackend, SQLAlchemyBackend
from shqaff.consumer import Consumer
from shqaff.event_loop import process_once
from shqaff.producer import create_task
from shqaff.registry import register_consumer
from shqaff.status import TaskStatus


@pytest.fixture(params=["memory", "sqlite", "fakeredis"])
def backend(request, sqlite_session):
    if request.param == "memory":
        return InMemoryBackend()
    if request.param == "sqlite":
        return SQLAlchemyBackend(sqlite_session)
    return RedisBackend(fakeredis.FakeRedis(decode_responses=True), prefix="loop")


class Recorder(Consumer):
    name = "recorder"
    seen: list = []

    def run(self, payload: dict) -> None:
        Recorder.seen.append(payload)


class Boom(Consumer):
    name = "boom"

    def run(self, payload: dict) -> None:
        raise RuntimeError("kaboom")


@pytest.fixture(autouse=True)
def reset_recorder():
    Recorder.seen = []


def test_successful_task_is_done(backend, faker):
    register_consumer(Recorder)
    payload = {"user": faker.name()}
    task = create_task(backend, task_name="j", consumer="recorder", payload=payload)

    assert process_once(backend) == 1

    done = backend.get(task.id)
    assert done.status == TaskStatus.DONE.value
    assert done.error is None
    assert done.last_attempt_at is not None
    assert done.updated_at is not None
    assert Recorder.seen == [payload]


def test_failure_requeues_until_max_retries(backend):
    register_consumer(Boom)
    task = create_task(backend, task_name="j", consumer="boom", payload={}, max_retries=2)

    process_once(backend, retry_delay=0)
    first = backend.get(task.id)
    assert (first.status, first.retries) == (TaskStatus.PENDING.value, 1)
    assert "kaboom" in first.error

    process_once(backend, retry_delay=0)
    final = backend.get(task.id)
    assert (final.status, final.retries) == (TaskStatus.FAILED.value, 2)

    assert process_once(backend, retry_delay=0) == 0


def test_tasks_for_unregistered_consumers_are_left_pending(backend):
    register_consumer(Recorder)
    orphan = create_task(backend, task_name="o", consumer="nobody", payload={})
    mine = create_task(backend, task_name="m", consumer="recorder", payload={"i": 1})

    assert process_once(backend, batch_size=1) == 1

    assert backend.get(orphan.id).status == TaskStatus.PENDING.value
    assert backend.get(mine.id).status == TaskStatus.DONE.value


def test_nothing_is_claimed_without_registered_consumers(backend):
    task = create_task(backend, task_name="o", consumer="recorder", payload={})
    assert process_once(backend) == 0
    assert backend.get(task.id).status == TaskStatus.PENDING.value


def test_tasks_run_in_creation_order(backend):
    register_consumer(Recorder)
    for i in range(5):
        create_task(backend, task_name=f"t{i}", consumer="recorder", payload={"i": i})

    process_once(backend, batch_size=5)
    assert [p["i"] for p in Recorder.seen] == list(range(5))


def test_process_once_still_accepts_a_plain_session(sqlite_session):
    register_consumer(Recorder)
    task = create_task(sqlite_session, task_name="j", consumer="recorder", payload={"a": 1})

    process_once(sqlite_session)

    assert SQLAlchemyBackend(sqlite_session).get(task.id).status == TaskStatus.DONE.value
