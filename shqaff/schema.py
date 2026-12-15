"""Create and upgrade the SQL schema.

``Base.metadata.create_all`` creates missing tables but never adds columns to
an existing one, so a ``task_queue`` table created by an older shqaff is
upgraded here. Every step is idempotent and safe to run on each start.
"""

from __future__ import annotations

from typing import Union

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

from shqaff.models import Base, TaskQueue

# column name -> SQL type, for nullable columns added after 0.0.3
_ADDED_COLUMNS = {
    "next_attempt_at": "TIMESTAMP",  # delayed retries (#19)
}


def ensure_schema(bind: Union[Engine, Connection]) -> None:
    """Create the task table, then add any column an older version lacks."""
    Base.metadata.create_all(bind=bind)

    table = TaskQueue.__tablename__
    present = {c["name"] for c in inspect(bind).get_columns(table)}
    missing = {name: sql for name, sql in _ADDED_COLUMNS.items() if name not in present}
    if not missing:
        return

    # PostgreSQL can skip a column another worker added meanwhile.
    guard = "IF NOT EXISTS " if bind.dialect.name == "postgresql" else ""
    statements = [
        f"ALTER TABLE {table} ADD COLUMN {guard}{name} {sql}" for name, sql in missing.items()
    ]
    if isinstance(bind, Connection):
        for stmt in statements:
            bind.execute(text(stmt))
    else:
        with bind.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))
