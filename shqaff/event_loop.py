import inspect
import logging
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Type

from shqaff.backends import TaskRecord, as_backend
from shqaff.consumer import Consumer, TaskContext
from shqaff.registry import consumer_registry
from shqaff.status import TaskStatus
from shqaff.task import Task

logger = logging.getLogger("shqaff")

#: Seconds before the first retry; each further retry waits twice as long.
DEFAULT_RETRY_DELAY = 60.0
#: Upper bound for a single retry delay, in seconds.
DEFAULT_MAX_RETRY_DELAY = 3600.0


def backoff_delay(retries: int, *, base: float, cap: float) -> float:
    """Seconds to wait after the ``retries``-th failure: ``base * 2**(retries-1)``."""
    if base <= 0:
        return 0.0
    # min(..., 64) keeps the power finite however many retries are allowed
    return min(cap, base * 2 ** min(max(retries - 1, 0), 64))


@lru_cache(maxsize=None)
def _wants_context(consumer_cls: Type[Consumer]) -> bool:
    """Does ``run`` take a ``task`` keyword (or ``**kwargs``)?"""
    try:
        params = inspect.signature(consumer_cls.run).parameters.values()
    except (TypeError, ValueError):  # pragma: no cover - exotic callables
        return False
    return any(
        p.kind is inspect.Parameter.VAR_KEYWORD
        or (
            p.name == "task"
            and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
        for p in params
    )


def _run(consumer_cls: Type[Consumer], record: TaskRecord) -> None:
    consumer = consumer_cls()
    # Payload is passed as stored (it may be None), as before.
    if _wants_context(consumer_cls):
        context = TaskContext(
            id=record.id,
            task_name=record.task_name,
            attempt=record.retries + 1,
            max_retries=record.max_retries,
        )
        consumer.run(record.payload, task=context)  # type: ignore[arg-type, call-arg]
    else:
        consumer.run(record.payload)  # type: ignore[arg-type]


def process_once(
    db: Any,
    batch_size: int = 10,
    *,
    retry_delay: float = DEFAULT_RETRY_DELAY,
    max_retry_delay: float = DEFAULT_MAX_RETRY_DELAY,
) -> int:
    """Claim and run one batch of tasks; return how many were run.

    ``db`` is any :class:`~shqaff.backends.TaskBackend`, or a SQLAlchemy
    session (wrapped in a :class:`~shqaff.backends.SQLAlchemyBackend`). Only
    tasks for registered consumers are claimed, so a worker never takes, and
    blocks, work it cannot do.

    A failed task is retried after ``retry_delay * 2**(retries-1)`` seconds,
    at most ``max_retry_delay``; ``retry_delay=0`` retries on the next poll.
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
            _run(consumer_registry[record.consumer], record)
            task.succeed()
        except Exception as e:
            record.retries += 1
            record.error = str(e)

            if record.retries >= record.max_retries:
                task.fail()
                logger.warning(
                    "task %s (%s) failed for good after %s attempts: %s",
                    record.id, record.task_name, record.retries, e,
                )
            else:
                record.status = TaskStatus.PENDING.value
                delay = backoff_delay(record.retries, base=retry_delay, cap=max_retry_delay)
                record.next_attempt_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=delay) if delay else None
                )
                logger.warning(
                    "task %s (%s) attempt %s/%s failed, retrying in %ss: %s",
                    record.id, record.task_name, record.retries, record.max_retries, delay, e,
                )

        finally:
            record.updated_at = datetime.now(timezone.utc)
            backend.save(record)

    return len(records)


def process_tasks(
    db: Any,
    poll_interval: int = 5,
    batch_size: int = 10,
    *,
    retry_delay: float = DEFAULT_RETRY_DELAY,
    max_retry_delay: float = DEFAULT_MAX_RETRY_DELAY,
) -> None:
    backend = as_backend(db)
    while True:
        process_once(
            backend,
            batch_size=batch_size,
            retry_delay=retry_delay,
            max_retry_delay=max_retry_delay,
        )
        time.sleep(poll_interval)
