from typing import Any, Optional, Union

from sqlalchemy.orm import Session, scoped_session

from shqaff.backends import TaskRecord, as_backend
from shqaff.models import TaskQueue
from shqaff.repository import TaskRepository


def create_task(
    db: Any,
    task_name: str,
    consumer: str,
    payload: Optional[dict],
    max_retries: int = 3,
) -> Union[TaskQueue, TaskRecord]:
    """Enqueue a task.

    With a SQLAlchemy session (PostgreSQL, SQLite) this returns the ORM
    :class:`TaskQueue` row, attached to the session, as it did before the
    backend layer: callers may change it and commit, or delete it. With a
    :class:`~shqaff.backends.TaskBackend` it returns a detached
    :class:`TaskRecord`.
    """
    if isinstance(db, (Session, scoped_session)):
        return TaskRepository(db).create(  # type: ignore[arg-type]
            task_name=task_name,
            consumer=consumer,
            payload=payload,
            max_retries=max_retries,
        )
    return as_backend(db).create(
        task_name=task_name,
        consumer=consumer,
        payload=payload,
        max_retries=max_retries,
    )
