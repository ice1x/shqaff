from typing import Any, Optional

from shqaff.backends import TaskRecord, as_backend


def create_task(
    db: Any,
    task_name: str,
    consumer: str,
    payload: Optional[dict],
    max_retries: int = 3,
) -> TaskRecord:
    """Enqueue a task. ``db`` is a TaskBackend or a SQLAlchemy session."""
    return as_backend(db).create(
        task_name=task_name,
        consumer=consumer,
        payload=payload,
        max_retries=max_retries,
    )
