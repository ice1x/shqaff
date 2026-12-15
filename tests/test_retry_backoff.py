"""Failed tasks are retried with exponential backoff, not on the next poll (#19)."""

from datetime import datetime, timedelta, timezone

import fakeredis
import pytest

from shqaff.backends import InMemoryBackend, RedisBackend, SQLAlchemyBackend
from shqaff.consumer import Consumer
from shqaff.event_loop import backoff_delay, process_once
from shqaff.producer import create_task
from shqaff.registry import register_consumer
from shqaff.status import TaskStatus


@pytest.fixture(params=["memory", "sqlite", "fakeredis"])
def backend(request):
    if request.param == "memory":
        return InMemoryBackend()
    if request.param == "sqlite":
        return SQLAlchemyBackend(request.getfixturevalue("sqlite_session"))
    return RedisBackend(fakeredis.FakeRedis(decode_responses=True), prefix="backoff")


class Flaky(Consumer):
    name = "flaky"
    calls = 0

    def run(self, payload: dict) -> None:
        Flaky.calls += 1
        raise ConnectionError("api down")


class Fine(Consumer):
    name = "fine"
    seen: list = []

    def run(self, payload: dict) -> None:
        Fine.seen.append(payload["i"])


@pytest.fixture(autouse=True)
def _reset():
    Flaky.calls = 0
    Fine.seen = []


def _make_due(backend, task_id):
    backend.update(task_id, next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1))


# -- the delay formula ------------------------------------------------------


@pytest.mark.parametrize(
    "retries,expected",
    [(1, 60), (2, 120), (3, 240), (4, 480), (7, 3600), (50, 3600)],
)
def test_backoff_delay_doubles_and_is_capped(retries, expected):
    assert backoff_delay(retries, base=60, cap=3600) == expected


def test_zero_base_means_no_delay():
    assert backoff_delay(3, base=0, cap=3600) == 0


# -- the event loop ---------------------------------------------------------


def test_failed_task_is_not_retried_before_its_delay(backend):
    register_consumer(Flaky)
    task = create_task(backend, "t", "flaky", {}, max_retries=3)

    before = datetime.now(timezone.utc)
    assert process_once(backend, retry_delay=60) == 1
    record = backend.get(task.id)

    assert record.status == TaskStatus.PENDING.value
    assert record.retries == 1
    assert before + timedelta(seconds=59) < record.next_attempt_at
    assert record.next_attempt_at < datetime.now(timezone.utc) + timedelta(seconds=61)

    assert process_once(backend, retry_delay=60) == 0
    assert Flaky.calls == 1


def test_failed_task_is_retried_once_the_delay_has_passed(backend):
    register_consumer(Flaky)
    task = create_task(backend, "t", "flaky", {}, max_retries=3)
    process_once(backend, retry_delay=60)

    _make_due(backend, task.id)
    assert process_once(backend, retry_delay=60) == 1
    assert Flaky.calls == 2


def test_attempts_are_spread_by_the_backoff(backend):
    register_consumer(Flaky)
    task = create_task(backend, "t", "flaky", {}, max_retries=4)

    gaps = []
    for _ in range(3):
        start = datetime.now(timezone.utc)
        process_once(backend, retry_delay=10, max_retry_delay=3600)
        gaps.append((backend.get(task.id).next_attempt_at - start).total_seconds())
        _make_due(backend, task.id)

    assert [round(g) for g in gaps] == [10, 20, 40]


def test_last_attempt_fails_the_task_without_scheduling_another(backend):
    register_consumer(Flaky)
    task = create_task(backend, "t", "flaky", {}, max_retries=2)
    process_once(backend)
    _make_due(backend, task.id)
    process_once(backend)

    record = backend.get(task.id)
    assert (record.status, record.retries) == (TaskStatus.FAILED.value, 2)
    assert "api down" in record.error


def test_zero_retry_delay_keeps_the_immediate_retry(backend):
    register_consumer(Flaky)
    task = create_task(backend, "t", "flaky", {}, max_retries=3)

    process_once(backend, retry_delay=0)
    assert backend.get(task.id).next_attempt_at is None
    assert process_once(backend, retry_delay=0) == 1


def test_a_waiting_retry_does_not_block_the_tasks_behind_it(backend):
    register_consumer(Flaky)
    register_consumer(Fine)
    create_task(backend, "t", "flaky", {}, max_retries=3)
    process_once(backend, batch_size=1)

    for i in range(3):
        create_task(backend, f"f{i}", "fine", {"i": i})
    assert process_once(backend, batch_size=3) == 3
    assert Fine.seen == [0, 1, 2]


def test_unregistered_consumer_tasks_do_not_block_the_batch(backend):
    register_consumer(Fine)
    create_task(backend, "typo", "fien", {})
    for i in range(2):
        create_task(backend, f"f{i}", "fine", {"i": i})

    assert process_once(backend, batch_size=2) == 2
    assert Fine.seen == [0, 1]
