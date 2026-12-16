"""SQL schedules (PostgreSQL, SQLite) in the ``task_schedule`` table.

Schedules share the task backend's session, so a due schedule's new task and
its advanced ``next_run_at`` are committed in one transaction. Due rows are
read with ``FOR UPDATE SKIP LOCKED`` (PostgreSQL) and advanced with a
compare-and-set on ``next_run_at``, so concurrent schedulers -- on SQLite as
well -- enqueue each run once.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any, Dict, List, Optional

from shqaff.backends.base import TaskRecord
from shqaff.backends.sql import SQLAlchemyBackend, _as_utc, _to_naive_utc, to_record
from shqaff.models import ScheduleRow, TaskQueue
from shqaff.scheduler.base import Schedule, Scheduler, next_run_after
from shqaff.status import TaskStatus


def _to_schedule(row: Any) -> Schedule:
    return Schedule(
        name=row.name,
        task_name=row.task_name,
        consumer=row.consumer,
        interval=float(row.interval_seconds),
        next_run_at=_as_utc(row.next_run_at),  # type: ignore[arg-type]
        payload=copy.deepcopy(row.payload),
        max_retries=row.max_retries,
        enabled=bool(row.enabled),
        last_enqueued_at=_as_utc(row.last_enqueued_at),
    )


class SQLAlchemyScheduler(Scheduler):
    """Schedules stored next to ``task_queue``; see the module docstring.

    ``backend.init()`` (or ``init_db()``) creates the table.
    """

    backend: SQLAlchemyBackend

    def __init__(self, backend: SQLAlchemyBackend):
        super().__init__(backend)
        self.session = backend.session

    def _row(self, name: str) -> Any:
        return (
            self.session.query(ScheduleRow)
            .populate_existing()
            .filter(ScheduleRow.name == name)
            .one_or_none()
        )

    def _commit(self, row: Any) -> Schedule:
        try:
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(row)
        return _to_schedule(row)

    def _upsert(
        self,
        name: str,
        definition: Dict[str, Any],
        start_at: Optional[datetime],
        enabled: Optional[bool],
        now: datetime,
    ) -> Schedule:
        row = self._row(name)
        if row is None:
            row = ScheduleRow(
                name=name,
                next_run_at=_to_naive_utc(start_at or now),
                enabled=True if enabled is None else enabled,
            )
            self.session.add(row)
        else:
            if start_at is not None:
                row.next_run_at = _to_naive_utc(start_at)
            if enabled is not None:
                row.enabled = enabled
        row.task_name = definition["task_name"]
        row.consumer = definition["consumer"]
        row.payload = definition["payload"]
        row.max_retries = definition["max_retries"]
        row.interval_seconds = definition["interval"]
        return self._commit(row)

    def get(self, name: str) -> Optional[Schedule]:
        row = self._row(name)
        return _to_schedule(row) if row is not None else None

    def list(self) -> List[Schedule]:
        rows = (
            self.session.query(ScheduleRow)
            .populate_existing()
            .order_by(ScheduleRow.name)
            .all()
        )
        return [_to_schedule(r) for r in rows]

    def delete(self, name: str) -> bool:
        row = self._row(name)
        if row is None:
            return False
        self.session.delete(row)
        self.session.commit()
        return True

    def _set_enabled(self, name: str, enabled: bool) -> Optional[Schedule]:
        row = self._row(name)
        if row is None:
            return None
        row.enabled = enabled
        return self._commit(row)

    def _enqueue_due(self, now: datetime) -> List[TaskRecord]:
        naive_now = _to_naive_utc(now)
        try:
            due: List[Any] = (
                self.session.query(ScheduleRow)
                .populate_existing()
                .filter(
                    ScheduleRow.enabled.is_(True),
                    ScheduleRow.next_run_at <= naive_now,
                )
                .order_by(ScheduleRow.name)
                .with_for_update(skip_locked=True)
                .all()
            )
            tasks = []
            for row in due:
                seen = row.next_run_at
                upcoming = next_run_after(
                    _as_utc(seen), row.interval_seconds, now  # type: ignore[arg-type]
                )
                won = (
                    self.session.query(ScheduleRow)
                    .filter(
                        ScheduleRow.name == row.name,
                        ScheduleRow.next_run_at == seen,
                        ScheduleRow.enabled.is_(True),
                    )
                    .update(
                        {
                            ScheduleRow.next_run_at: _to_naive_utc(upcoming),
                            ScheduleRow.last_enqueued_at: naive_now,
                            ScheduleRow.updated_at: naive_now,
                        },
                        synchronize_session=False,
                    )
                )
                if won != 1:  # another scheduler took this run
                    continue
                task = TaskQueue(
                    task_name=row.task_name,
                    consumer=row.consumer,
                    payload=copy.deepcopy(row.payload),
                    max_retries=row.max_retries,
                    status=TaskStatus.PENDING.value,
                    retries=0,
                )
                self.session.add(task)
                tasks.append(task)
            self.session.flush()
            records = [to_record(t) for t in tasks]
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return records
