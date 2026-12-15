"""create_task keeps its 0.0.3 contract for SQLAlchemy sessions.

In 0.0.3 ``create_task(db=session, ...)`` returned the ORM ``TaskQueue`` row,
attached to the session: callers could change it and ``db.commit()``, or
``db.delete()`` it. Returning a detached ``TaskRecord`` instead made such a
change silently not persist. Backends still get a ``TaskRecord``.

Runs on SQLite always and on PostgreSQL when one is configured (the
``db`` fixture, available in docker-compose.test.yml and CI).
"""

import os

import fakeredis
import pytest

from shqaff.backends import InMemoryBackend, RedisBackend, SQLAlchemyBackend, TaskRecord
from shqaff.models import TaskQueue
from shqaff.producer import create_task
from shqaff.status import TaskStatus


def _postgres_configured():
    return bool(os.getenv("SHAQAFF_DB_HOST") or os.getenv("SHQAFF_TEST_POSTGRES_URL"))


@pytest.fixture(params=["sqlite", "postgres"])
def session(request):
    if request.param == "sqlite":
        return request.getfixturevalue("sqlite_session")
    if not _postgres_configured():
        pytest.skip("PostgreSQL is not configured")
    return request.getfixturevalue("db")


def test_session_gets_an_attached_orm_row(session, faker):
    task = create_task(session, "t", "c", {"to": faker.email()})

    assert isinstance(task, TaskQueue)
    assert task in session
    assert task.status == TaskStatus.PENDING.value


def test_changes_to_the_returned_row_persist_on_commit(session):
    task = create_task(session, "t", "c", {})

    task.max_retries = 9
    task.payload = {"changed": True}
    session.commit()

    session.expire_all()
    stored = session.get(TaskQueue, task.id)
    assert stored.max_retries == 9
    assert stored.payload == {"changed": True}


def test_the_returned_row_can_be_deleted_through_the_session(session):
    task = create_task(session, "t", "c", {})
    task_id = task.id

    session.delete(task)
    session.commit()

    assert session.get(TaskQueue, task_id) is None


def test_scoped_session_also_gets_an_orm_row(sqlite_engine):
    from sqlalchemy.orm import scoped_session, sessionmaker

    scoped = scoped_session(sessionmaker(bind=sqlite_engine))
    try:
        assert isinstance(create_task(scoped, "t", "c", {}), TaskQueue)
    finally:
        scoped.remove()


@pytest.fixture(params=["memory", "sqlite", "fakeredis"])
def backend(request):
    if request.param == "memory":
        return InMemoryBackend()
    if request.param == "sqlite":
        return SQLAlchemyBackend(request.getfixturevalue("sqlite_session"))
    return RedisBackend(fakeredis.FakeRedis(decode_responses=True), prefix="compat")


def test_backends_get_a_stored_task_record(backend, faker):
    payload = {"to": faker.email()}
    task = create_task(backend, "t", "c", payload, max_retries=2)

    assert isinstance(task, TaskRecord)
    stored = backend.get(task.id)
    assert (stored.payload, stored.max_retries) == (payload, 2)
    assert stored.status == TaskStatus.PENDING.value


def test_backend_records_persist_through_save(backend):
    task = create_task(backend, "t", "c", {})
    task.max_retries = 9
    backend.save(task)
    assert backend.get(task.id).max_retries == 9
