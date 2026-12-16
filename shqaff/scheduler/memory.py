"""In-process schedules for :class:`~shqaff.backends.InMemoryBackend`."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from shqaff.backends.base import TaskRecord
from shqaff.backends.memory import InMemoryBackend
from shqaff.scheduler.base import Schedule, Scheduler, next_run_after


class InMemoryScheduler(Scheduler):
    """Dict-backed schedules, kept on the backend object.

    Like the SQL and Redis schedulers, every scheduler made for the same
    backend sees the same schedules; they live as long as the backend.
    """

    backend: InMemoryBackend

    def __init__(self, backend: InMemoryBackend):
        super().__init__(backend)
        store = backend.__dict__.setdefault(
            "_shqaff_schedules", ({}, threading.Lock())
        )
        self._schedules: Dict[str, Schedule] = store[0]
        self._lock: threading.Lock = store[1]

    def _upsert(
        self,
        name: str,
        definition: Dict[str, Any],
        start_at: Optional[datetime],
        enabled: Optional[bool],
        now: datetime,
    ) -> Schedule:
        with self._lock:
            sched = self._schedules.get(name)
            if sched is None:
                sched = Schedule(name=name, next_run_at=start_at or now, **definition)
                sched.enabled = True if enabled is None else enabled
                self._schedules[name] = sched
            else:
                for key, value in definition.items():
                    setattr(sched, key, value)
                if start_at is not None:
                    sched.next_run_at = start_at
                if enabled is not None:
                    sched.enabled = enabled
            return sched.copy()

    def get(self, name: str) -> Optional[Schedule]:
        with self._lock:
            sched = self._schedules.get(name)
            return sched.copy() if sched else None

    def list(self) -> List[Schedule]:
        with self._lock:
            return [s.copy() for _, s in sorted(self._schedules.items())]

    def delete(self, name: str) -> bool:
        with self._lock:
            return self._schedules.pop(name, None) is not None

    def _set_enabled(self, name: str, enabled: bool) -> Optional[Schedule]:
        with self._lock:
            sched = self._schedules.get(name)
            if sched is None:
                return None
            sched.enabled = enabled
            return sched.copy()

    def _enqueue_due(self, now: datetime) -> List[TaskRecord]:
        created = []
        with self._lock:
            for _, sched in sorted(self._schedules.items()):
                if not sched.enabled or sched.next_run_at > now:
                    continue
                created.append(
                    self.backend.create(
                        task_name=sched.task_name,
                        consumer=sched.consumer,
                        payload=sched.payload,
                        max_retries=sched.max_retries,
                    )
                )
                sched.last_enqueued_at = now
                sched.next_run_at = next_run_after(sched.next_run_at, sched.interval, now)
        return created
