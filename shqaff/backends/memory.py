"""In-process backend: no persistence, handy for tests and prototyping."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from shqaff.backends.base import StatusLike, TaskBackend, TaskRecord, status_value
from shqaff.status import TaskStatus


class InMemoryBackend(TaskBackend):
    """Thread-safe dict-backed store. Data lives only as long as the object."""

    def __init__(self) -> None:
        self._tasks: Dict[int, TaskRecord] = {}
        self._next_id = 1
        self._lock = threading.Lock()

    def create(
        self,
        *,
        task_name: str,
        consumer: str,
        payload: Optional[dict] = None,
        max_retries: int = 3,
        status: StatusLike = TaskStatus.PENDING,
    ) -> TaskRecord:
        with self._lock:
            record = TaskRecord(
                id=self._next_id,
                task_name=task_name,
                consumer=consumer,
                payload=self._normalise({"payload": payload})["payload"],
                status=status_value(status),
                max_retries=max_retries,
                created_at=datetime.now(timezone.utc),
            )
            self._tasks[record.id] = record
            self._next_id += 1
            return record.copy()

    def get(self, task_id: int) -> Optional[TaskRecord]:
        with self._lock:
            record = self._tasks.get(task_id)
            return record.copy() if record else None

    def _select(self, status: Optional[StatusLike]) -> List[TaskRecord]:
        wanted = status_value(status) if status is not None else None
        return [
            t
            for _, t in sorted(self._tasks.items())
            if wanted is None or t.status == wanted
        ]

    def list(
        self,
        *,
        status: Optional[StatusLike] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[TaskRecord]:
        with self._lock:
            rows = self._select(status)[offset:]
            if limit is not None:
                rows = rows[:limit]
            return [t.copy() for t in rows]

    def count(self, *, status: Optional[StatusLike] = None) -> int:
        with self._lock:
            return len(self._select(status))

    def _write(self, task_id: int, fields: Dict[str, Any]) -> Optional[TaskRecord]:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            for key, value in fields.items():
                setattr(record, key, value)
            return record.copy()

    def delete(self, task_id: int) -> bool:
        with self._lock:
            return self._tasks.pop(task_id, None) is not None

    def claim_pending(
        self, batch_size: int = 10, *, consumers: Optional[Iterable[str]] = None
    ) -> List[TaskRecord]:
        allowed = set(consumers) if consumers is not None else None
        if batch_size <= 0 or allowed == set():
            return []
        now = datetime.now(timezone.utc)
        claimed: List[TaskRecord] = []
        with self._lock:
            for record in self._select(TaskStatus.PENDING):
                if allowed is not None and record.consumer not in allowed:
                    continue
                if record.next_attempt_at is not None and record.next_attempt_at > now:
                    continue
                record.status = TaskStatus.IN_PROGRESS.value
                record.last_attempt_at = now
                record.updated_at = now
                claimed.append(record.copy())
                if len(claimed) >= batch_size:
                    break
        return claimed
