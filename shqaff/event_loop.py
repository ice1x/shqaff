import time
from datetime import datetime, timezone
from typing import Any

from shqaff.backends import as_backend
from shqaff.registry import consumer_registry
from shqaff.status import TaskStatus
from shqaff.task import Task


def process_once(db: Any, batch_size: int = 10) -> int:
    """Claim and run one batch of tasks; return how many were run.

    ``db`` is any :class:`~shqaff.backends.TaskBackend`, or a SQLAlchemy
    session (wrapped in a :class:`~shqaff.backends.SQLAlchemyBackend`). Only
    tasks for registered consumers are claimed, so a worker never takes, and
    blocks, work it cannot do.
    """
    backend = as_backend(db)
    consumers = list(consumer_registry)
    if not consumers:
        return 0

    # claim_pending has already moved each task pending -> in_progress.
    records = backend.claim_pending(batch_size, consumers=consumers)

    for record in records:
        task = Task(record)
        try:
            # Payload is passed as stored (it may be None), as before.
            consumer_registry[record.consumer]().run(record.payload)  # type: ignore[arg-type]
            task.succeed()
        except Exception as e:
            record.retries += 1
            record.error = str(e)

            if record.retries >= record.max_retries:
                task.fail()
            else:
                record.status = TaskStatus.PENDING.value

        finally:
            record.updated_at = datetime.now(timezone.utc)
            backend.save(record)

    return len(records)


def process_tasks(db: Any, poll_interval: int = 5, batch_size: int = 10) -> None:
    backend = as_backend(db)
    while True:
        process_once(backend, batch_size=batch_size)
        time.sleep(poll_interval)
