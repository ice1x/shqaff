"""Pluggable storage for the task queue.

Pick a backend by URL with :func:`create_backend`::

    create_backend("postgresql+psycopg2://user:pass@host/db")  # SQLAlchemyBackend
    create_backend("sqlite:///tasks.sqlite")                    # SQLAlchemyBackend
    create_backend("redis://localhost:6379/0", prefix="jobs")   # RedisBackend
    create_backend("memory://")                                 # InMemoryBackend
"""

from __future__ import annotations

from typing import Any

from shqaff.backends.base import TaskBackend, TaskRecord
from shqaff.backends.memory import InMemoryBackend
from shqaff.backends.redis import RedisBackend
from shqaff.backends.sql import SQLAlchemyBackend

__all__ = [
    "InMemoryBackend",
    "RedisBackend",
    "SQLAlchemyBackend",
    "TaskBackend",
    "TaskRecord",
    "as_backend",
    "create_backend",
    "is_redis_url",
]

_REDIS_SCHEMES = ("redis://", "rediss://", "unix://")


def is_redis_url(url: str) -> bool:
    return url.startswith(_REDIS_SCHEMES)


def create_backend(url: str, *, init: bool = True, **kwargs: Any) -> TaskBackend:
    """Build the backend a URL names.

    ``redis://``, ``rediss://`` and ``unix://`` URLs give a
    :class:`RedisBackend` (``kwargs`` may carry ``prefix`` and client options),
    ``memory://`` an :class:`InMemoryBackend`, and anything else is handed to
    SQLAlchemy (``kwargs`` go to ``create_engine``). With ``init`` set the
    backend prepares its storage (creates the table, pings Redis).
    """
    if not url:
        raise ValueError("A backend URL is required")

    backend: TaskBackend
    if is_redis_url(url):
        backend = RedisBackend.from_url(url, **kwargs)
    elif url.startswith("memory://"):
        backend = InMemoryBackend()
    else:
        backend = SQLAlchemyBackend.from_url(url, **kwargs)
    if init:
        backend.init()
    return backend


def as_backend(db: Any) -> TaskBackend:
    """Accept a backend, or wrap a SQLAlchemy session for backward compat."""
    if isinstance(db, TaskBackend):
        return db
    from sqlalchemy.orm import Session, scoped_session

    if isinstance(db, (Session, scoped_session)):
        return SQLAlchemyBackend(db)  # type: ignore[arg-type]  # scoped proxy
    raise TypeError(
        f"Expected a TaskBackend or SQLAlchemy Session, got {type(db).__name__}"
    )
