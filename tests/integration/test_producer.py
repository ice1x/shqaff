"""create_task on real PostgreSQL and Redis backends (see conftest.py)."""

from shqaff.backends import TaskRecord
from shqaff.producer import create_task
from shqaff.status import TaskStatus


def test_create_task_stores_a_record(backend, faker):
    payload = {"to": faker.email(), "n": faker.random_int()}
    task = create_task(backend, "welcome", "send_email", payload, max_retries=2)

    assert isinstance(task, TaskRecord)
    stored = backend.get(task.id)
    assert stored.payload == payload
    assert stored.max_retries == 2
    assert stored.status == TaskStatus.PENDING.value


def test_saved_changes_persist(backend):
    task = create_task(backend, "t", "c", {})
    task.max_retries = 9
    task.payload = {"changed": True}
    backend.save(task)

    stored = backend.get(task.id)
    assert (stored.max_retries, stored.payload) == (9, {"changed": True})
