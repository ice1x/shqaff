"""Consumers may ask for the task context: id, name, attempt (#18)."""

from datetime import datetime, timedelta, timezone

import pytest

from shqaff.backends import InMemoryBackend
from shqaff.consumer import Consumer, TaskContext
from shqaff.event_loop import process_once
from shqaff.producer import create_task
from shqaff.registry import register_consumer
from shqaff.status import TaskStatus


@pytest.fixture
def backend():
    return InMemoryBackend()


class PayloadOnly(Consumer):
    name = "payload_only"
    seen: list = []

    def run(self, payload: dict) -> None:
        PayloadOnly.seen.append(payload)


class WithContext(Consumer):
    name = "with_context"
    seen: list = []
    fail_first = False

    def run(self, payload: dict, task: TaskContext) -> None:
        WithContext.seen.append(task)
        if WithContext.fail_first and task.attempt == 1:
            raise RuntimeError("first attempt fails")


class WithKwargs(Consumer):
    name = "with_kwargs"
    seen: list = []

    def run(self, payload: dict, **kwargs) -> None:
        WithKwargs.seen.append(kwargs)


class OptionalContext(Consumer):
    name = "optional_context"
    seen: list = []

    def run(self, payload: dict, task: TaskContext = None) -> None:
        OptionalContext.seen.append(task)


@pytest.fixture(autouse=True)
def _reset():
    PayloadOnly.seen = []
    WithContext.seen = []
    WithContext.fail_first = False
    WithKwargs.seen = []
    OptionalContext.seen = []


def test_payload_only_consumers_are_unchanged(backend):
    register_consumer(PayloadOnly)
    task = create_task(backend, "job", "payload_only", {"a": 1})

    process_once(backend)

    assert PayloadOnly.seen == [{"a": 1}]
    assert backend.get(task.id).status == TaskStatus.DONE.value


def test_context_carries_id_name_attempt_and_max_retries(backend):
    register_consumer(WithContext)
    task = create_task(backend, "ingest:S03", "with_context", {}, max_retries=3)

    process_once(backend)

    assert WithContext.seen == [
        TaskContext(id=task.id, task_name="ingest:S03", attempt=1, max_retries=3)
    ]


def test_attempt_counts_up_after_a_failure(backend):
    WithContext.fail_first = True
    register_consumer(WithContext)
    task = create_task(backend, "t", "with_context", {}, max_retries=3)

    process_once(backend)
    backend.update(task.id, next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    process_once(backend)

    assert [c.attempt for c in WithContext.seen] == [1, 2]
    assert backend.get(task.id).status == TaskStatus.DONE.value


def test_kwargs_consumers_get_the_context(backend):
    register_consumer(WithKwargs)
    task = create_task(backend, "t", "with_kwargs", {})

    process_once(backend)

    assert WithKwargs.seen == [
        {"task": TaskContext(id=task.id, task_name="t", attempt=1, max_retries=3)}
    ]


def test_optional_task_parameter_gets_the_context(backend):
    register_consumer(OptionalContext)
    create_task(backend, "t", "optional_context", {})

    process_once(backend)

    assert isinstance(OptionalContext.seen[0], TaskContext)


def test_context_is_read_only():
    ctx = TaskContext(id=1, task_name="t", attempt=1, max_retries=3)
    with pytest.raises(Exception):
        ctx.attempt = 2
