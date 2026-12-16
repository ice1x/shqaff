"""Periodic tasks: enqueue a task every interval (opt-in, #8).

::

    from datetime import timedelta
    from shqaff import create_backend
    from shqaff.scheduler import create_scheduler

    backend = create_backend("postgresql+psycopg2://user:pass@host/db")
    scheduler = create_scheduler(backend)
    scheduler.add(
        "radar-etl",
        task_name="radar_etl",
        consumer="radar_etl",
        every=timedelta(days=1),
        start_at=datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc),
    )
    scheduler.run(tick=1.0)   # or: shqaff scheduler

The scheduler only enqueues; workers (``process_tasks``) run the tasks as
usual. Schedules live in the same store as the tasks, and any number of
schedulers may run at once: each due run is enqueued exactly once.
"""

from __future__ import annotations

import threading
from typing import Any, Optional

from shqaff.backends import (
    InMemoryBackend,
    RedisBackend,
    SQLAlchemyBackend,
    TaskBackend,
    as_backend,
)
from shqaff.scheduler.base import Schedule, Scheduler, next_run_after
from shqaff.scheduler.memory import InMemoryScheduler
from shqaff.scheduler.redis import RedisScheduler
from shqaff.scheduler.sql import SQLAlchemyScheduler

__all__ = [
    "InMemoryScheduler",
    "RedisScheduler",
    "SQLAlchemyScheduler",
    "Schedule",
    "Scheduler",
    "create_scheduler",
    "next_run_after",
    "run_scheduler",
]


def create_scheduler(db: Any) -> Scheduler:
    """The scheduler for a task backend (or a SQLAlchemy session)."""
    backend: TaskBackend = as_backend(db)
    if isinstance(backend, SQLAlchemyBackend):
        return SQLAlchemyScheduler(backend)
    if isinstance(backend, RedisBackend):
        return RedisScheduler(backend)
    if isinstance(backend, InMemoryBackend):
        return InMemoryScheduler(backend)
    raise TypeError(
        f"No scheduler for {type(backend).__name__}: subclass "
        "shqaff.scheduler.Scheduler for a custom backend"
    )


def run_scheduler(
    db: Any,
    *,
    tick: float = 1.0,
    stop: Optional[threading.Event] = None,
    max_ticks: Optional[int] = None,
) -> int:
    """Tick ``db``'s scheduler every ``tick`` seconds until ``stop`` is set.

    ``db`` is a :class:`Scheduler`, a task backend or a SQLAlchemy session.
    Returns the number of tasks enqueued.
    """
    scheduler = db if isinstance(db, Scheduler) else create_scheduler(db)
    return scheduler.run(tick=tick, stop=stop, max_ticks=max_ticks)
