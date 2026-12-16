"""Storage-agnostic contract for periodic schedules.

A schedule enqueues one task every ``interval`` seconds, starting at
``next_run_at``. :meth:`Scheduler.tick` enqueues a task for each schedule that
is due and moves its ``next_run_at`` to the first point of its grid
(``start + k * interval``) after now. Runs missed while no scheduler was
ticking are coalesced into one task, and the schedule keeps its phase: a daily
schedule started at 03:00 stays at 03:00.

Implementations advance ``next_run_at`` with a compare-and-set in the same
atomic step that enqueues the task, so any number of schedulers may tick the
same store and each due run is enqueued exactly once.
"""

from __future__ import annotations

import copy
import logging
import math
import threading
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Union

from shqaff.backends.base import TaskBackend, TaskRecord

logger = logging.getLogger("shqaff")

Interval = Union[int, float, timedelta]


@dataclass
class Schedule:
    """A backend-neutral snapshot of one schedule (a detached value)."""

    name: str
    task_name: str
    consumer: str
    #: Seconds between runs.
    interval: float
    #: When the schedule is next due (aware UTC).
    next_run_at: datetime
    payload: Optional[dict] = None
    max_retries: int = 3
    enabled: bool = True
    #: When the last task was enqueued (aware UTC); ``None`` = never.
    last_enqueued_at: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def copy(self) -> "Schedule":
        return copy.deepcopy(self)


def as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Aware UTC; a naive datetime is taken to be UTC already."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def interval_seconds(every: Interval) -> float:
    seconds = every.total_seconds() if isinstance(every, timedelta) else float(every)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"every must be a positive interval, got {every!r}")
    return seconds


def next_run_after(start: datetime, interval: float, now: datetime) -> datetime:
    """The first point of ``start + k * interval`` (k >= 0) later than ``now``."""
    if not interval > 0:
        raise ValueError(f"interval must be positive, got {interval!r}")
    if start > now:
        return start
    elapsed = (now - start).total_seconds()
    steps = math.floor(elapsed / interval) + 1
    nxt = start + timedelta(seconds=steps * interval)
    while nxt <= now:  # float rounding at a grid point
        steps += 1
        nxt = start + timedelta(seconds=steps * interval)
    return nxt


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Scheduler(ABC):
    """Abstract schedule store that enqueues into a :class:`TaskBackend`."""

    def __init__(self, backend: TaskBackend):
        self.backend = backend

    # -- definitions ----------------------------------------------------
    def add(
        self,
        name: str,
        *,
        task_name: str,
        consumer: str,
        every: Interval,
        payload: Optional[dict] = None,
        max_retries: int = 3,
        start_at: Optional[datetime] = None,
        enabled: Optional[bool] = None,
    ) -> Schedule:
        """Create the schedule ``name`` or update it if it exists.

        A new schedule is first due at ``start_at`` (default: now). Adding an
        existing name again replaces its definition but keeps its
        ``next_run_at`` and paused state unless ``start_at`` or ``enabled``
        is given, so declaring schedules on every application start neither
        resets their cadence nor fires them again.
        """
        if not name:
            raise ValueError("A schedule name is required")
        definition = {
            "task_name": task_name,
            "consumer": consumer,
            "payload": copy.deepcopy(payload),
            "max_retries": int(max_retries),
            "interval": interval_seconds(every),
        }
        return self._upsert(name, definition, as_utc(start_at), enabled, _now())

    @abstractmethod
    def _upsert(
        self,
        name: str,
        definition: Dict[str, Any],
        start_at: Optional[datetime],
        enabled: Optional[bool],
        now: datetime,
    ) -> Schedule:
        """Store the schedule; see :meth:`add` for what is kept."""

    @abstractmethod
    def get(self, name: str) -> Optional[Schedule]:
        """Return the schedule, or ``None`` if there is no such name."""

    @abstractmethod
    def list(self) -> List[Schedule]:
        """Return every schedule, ordered by name."""

    @abstractmethod
    def delete(self, name: str) -> bool:
        """Remove the schedule; ``False`` if there was nothing to remove."""

    def pause(self, name: str) -> Optional[Schedule]:
        """Stop enqueueing for ``name``; ``None`` if there is no such name."""
        return self._set_enabled(name, False)

    def resume(self, name: str) -> Optional[Schedule]:
        """Enqueue for ``name`` again. If it fell due while paused, the next
        tick enqueues one task for the whole pause."""
        return self._set_enabled(name, True)

    @abstractmethod
    def _set_enabled(self, name: str, enabled: bool) -> Optional[Schedule]:
        """Flip the enabled flag."""

    # -- enqueueing -----------------------------------------------------
    def tick(self, now: Optional[datetime] = None) -> List[TaskRecord]:
        """Enqueue one task for every due schedule; return the new tasks."""
        moment = as_utc(now) or _now()
        created = self._enqueue_due(moment)
        for task in created:
            logger.info("Scheduled task %s enqueued (%s)", task.id, task.task_name)
        return created

    @abstractmethod
    def _enqueue_due(self, now: datetime) -> List[TaskRecord]:
        """Atomically, per schedule: create the task and advance next_run_at."""

    def run(
        self,
        *,
        tick: float = 1.0,
        stop: Optional[threading.Event] = None,
        max_ticks: Optional[int] = None,
    ) -> int:
        """Tick every ``tick`` seconds until ``stop`` is set (or ``max_ticks``
        ticks have run). A failing tick is logged and retried on the next one.
        Returns the number of tasks enqueued."""
        if tick < 0:
            raise ValueError(f"tick must not be negative, got {tick!r}")
        stop = stop or threading.Event()
        enqueued = 0
        ticks = 0
        while not stop.is_set():
            try:
                enqueued += len(self.tick())
            except Exception:
                logger.exception("Scheduler tick failed")
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            stop.wait(tick)
        return enqueued
