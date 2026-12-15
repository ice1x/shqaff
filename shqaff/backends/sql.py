"""SQLAlchemy backend: PostgreSQL in production, SQLite in tests."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import create_engine, or_
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from shqaff.backends.base import StatusLike, TaskBackend, TaskRecord
from shqaff.models import TaskQueue
from shqaff.repository import TaskRepository
from shqaff.schema import ensure_schema
from shqaff.status import TaskStatus


def _to_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Columns are ``TIMESTAMP`` without a zone: store UTC, zone stripped."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def to_record(row: Any) -> TaskRecord:
    # ``Any``: the legacy Column-style model gives mypy Column[...] attributes.
    return TaskRecord(
        id=row.id,
        task_name=row.task_name,
        consumer=row.consumer,
        payload=row.payload,
        status=row.status,
        retries=row.retries,
        max_retries=row.max_retries,
        error=row.error,
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_attempt_at=row.last_attempt_at,
        next_attempt_at=_as_utc(row.next_attempt_at),
    ).copy()


class SQLAlchemyBackend(TaskBackend):
    """Stores tasks in the ``task_queue`` table through a SQLAlchemy session.

    On PostgreSQL, :meth:`claim_pending` uses ``SELECT ... FOR UPDATE SKIP
    LOCKED`` and flips the claimed rows to ``in_progress`` in the same
    transaction, so concurrent workers never claim the same task.
    """

    def __init__(self, session: Session, *, engine: Optional[Engine] = None):
        self.session = session
        self._repo = TaskRepository(session)
        # Set only when the backend created the engine itself (from_url).
        self._owned_engine = engine

    @classmethod
    def from_url(cls, url: str, **engine_kwargs: Any) -> "SQLAlchemyBackend":
        engine_kwargs.setdefault("pool_pre_ping", True)
        engine = create_engine(url, **engine_kwargs)
        return cls(sessionmaker(bind=engine)(), engine=engine)

    def init(self) -> None:
        ensure_schema(self.session.get_bind())

    def close(self) -> None:
        self.session.close()
        if self._owned_engine is not None:
            self._owned_engine.dispose()

    def create(
        self,
        *,
        task_name: str,
        consumer: str,
        payload: Optional[dict] = None,
        max_retries: int = 3,
        status: StatusLike = TaskStatus.PENDING,
    ) -> TaskRecord:
        row = self._repo.create(
            task_name=task_name,
            consumer=consumer,
            payload=payload,
            max_retries=max_retries,
            status=status,
        )
        return to_record(row)

    def get(self, task_id: int) -> Optional[TaskRecord]:
        row = self._repo.get(task_id)
        return to_record(row) if row is not None else None

    def list(
        self,
        *,
        status: Optional[StatusLike] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[TaskRecord]:
        rows = self._repo.list(status=status, limit=limit, offset=offset)
        return [to_record(r) for r in rows]

    def count(self, *, status: Optional[StatusLike] = None) -> int:
        return self._repo.count(status=status)

    def _write(self, task_id: int, fields: Dict[str, Any]) -> Optional[TaskRecord]:
        row: Any = self._repo.get(task_id)
        if row is None:
            return None
        if "next_attempt_at" in fields:
            fields = {**fields, "next_attempt_at": _to_naive_utc(fields["next_attempt_at"])}
        for key, value in fields.items():
            setattr(row, key, value)
        self.session.commit()
        self.session.refresh(row)
        return to_record(row)

    def delete(self, task_id: int) -> bool:
        return self._repo.delete(task_id)

    def claim_pending(
        self, batch_size: int = 10, *, consumers: Optional[Iterable[str]] = None
    ) -> List[TaskRecord]:
        allowed = list(consumers) if consumers is not None else None
        if batch_size <= 0 or allowed == []:
            return []

        now = datetime.now(timezone.utc)
        query = self.session.query(TaskQueue).filter(
            TaskQueue.status == TaskStatus.PENDING.value,
            or_(
                TaskQueue.next_attempt_at.is_(None),
                TaskQueue.next_attempt_at <= _to_naive_utc(now),
            ),
        )
        if allowed is not None:
            query = query.filter(TaskQueue.consumer.in_(allowed))
        query = (
            query.order_by(TaskQueue.id)
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )

        try:
            rows: List[Any] = query.all()
            for row in rows:
                row.status = TaskStatus.IN_PROGRESS.value
                row.last_attempt_at = now
                row.updated_at = now
            records = [to_record(r) for r in rows]
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return records
