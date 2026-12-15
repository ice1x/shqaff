"""Storage-agnostic contract for the task queue.

Everything above this layer (producer, event loop, CLI) talks to a
:class:`TaskBackend` and handles plain :class:`TaskRecord` values, so the queue
does not care whether tasks live in PostgreSQL, Redis or process memory.
"""

from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Union

from shqaff.status import TaskStatus

StatusLike = Union[TaskStatus, str]

#: Fields a caller may change through :meth:`TaskBackend.update`.
UPDATABLE_FIELDS = frozenset(
    {
        "task_name",
        "consumer",
        "payload",
        "max_retries",
        "retries",
        "status",
        "error",
        "next_attempt_at",
    }
)

#: Fields :meth:`TaskBackend.save` writes back: the updatable ones plus the
#: bookkeeping timestamps the event loop maintains.
SAVED_FIELDS = UPDATABLE_FIELDS | {"updated_at", "last_attempt_at"}


def status_value(status: StatusLike) -> str:
    return status.value if isinstance(status, TaskStatus) else str(status)


@dataclass
class TaskRecord:
    """A backend-neutral snapshot of one task.

    Records are detached values: mutating one changes nothing in storage until
    it is passed to :meth:`TaskBackend.save`.
    """

    id: int
    task_name: str
    consumer: str
    payload: Optional[dict] = None
    status: str = TaskStatus.PENDING.value
    retries: int = 0
    max_retries: int = 3
    error: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    last_attempt_at: Optional[datetime] = None
    #: When a failed task may be claimed again (aware UTC); ``None`` = now.
    next_attempt_at: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def copy(self) -> "TaskRecord":
        return copy.deepcopy(self)


class TaskBackend(ABC):
    """Abstract task storage.

    Implementations must make :meth:`claim_pending` atomic: a task handed to
    one caller is moved to ``in_progress`` before any other caller can see it
    as pending, so concurrent workers never run the same task twice.
    """

    # -- lifecycle ------------------------------------------------------
    def init(self) -> None:
        """Prepare storage (create tables, indexes, ...). Idempotent."""

    def close(self) -> None:
        """Release connections owned by the backend."""

    def __enter__(self) -> "TaskBackend":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- create / read --------------------------------------------------
    @abstractmethod
    def create(
        self,
        *,
        task_name: str,
        consumer: str,
        payload: Optional[dict] = None,
        max_retries: int = 3,
        status: StatusLike = TaskStatus.PENDING,
    ) -> TaskRecord:
        """Store a new task and return it with its assigned id."""

    @abstractmethod
    def get(self, task_id: int) -> Optional[TaskRecord]:
        """Return the task, or ``None`` if there is no such id."""

    @abstractmethod
    def list(
        self,
        *,
        status: Optional[StatusLike] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[TaskRecord]:
        """Return tasks ordered by id, optionally filtered by status."""

    @abstractmethod
    def count(self, *, status: Optional[StatusLike] = None) -> int:
        """Return the number of tasks, optionally filtered by status."""

    # -- update ---------------------------------------------------------
    def update(self, task_id: int, **fields: Any) -> Optional[TaskRecord]:
        """Change whitelisted fields; ``None`` if the task does not exist."""
        unknown = set(fields) - UPDATABLE_FIELDS
        if unknown:
            raise ValueError(f"Unknown or protected field(s): {sorted(unknown)}")
        return self._write(task_id, self._normalise(fields))

    def set_status(self, task_id: int, status: StatusLike) -> Optional[TaskRecord]:
        return self.update(task_id, status=status)

    def save(self, record: TaskRecord) -> Optional[TaskRecord]:
        """Persist the mutable fields of ``record``; ``None`` if it is gone."""
        fields = {name: getattr(record, name) for name in SAVED_FIELDS}
        return self._write(record.id, self._normalise(fields))

    @abstractmethod
    def _write(self, task_id: int, fields: Dict[str, Any]) -> Optional[TaskRecord]:
        """Store already-validated ``fields`` on the task."""

    # -- delete ---------------------------------------------------------
    @abstractmethod
    def delete(self, task_id: int) -> bool:
        """Remove the task; ``False`` if there was nothing to remove."""

    # -- worker API -----------------------------------------------------
    @abstractmethod
    def claim_pending(
        self, batch_size: int = 10, *, consumers: Optional[Iterable[str]] = None
    ) -> List[TaskRecord]:
        """Atomically take up to ``batch_size`` pending tasks, oldest first.

        A task whose ``next_attempt_at`` lies in the future is not due yet and
        is skipped; it keeps its place by id once it is due. Claimed tasks
        are moved to ``in_progress`` with ``last_attempt_at`` set. With
        ``consumers`` given, only tasks for those consumers are taken; an
        empty collection claims nothing.
        """

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _normalise(fields: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(fields)
        if "status" in out:
            out["status"] = status_value(out["status"])
        if out.get("payload") is not None:
            out["payload"] = copy.deepcopy(out["payload"])
        return out
