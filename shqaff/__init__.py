"""shqaff — a lightweight task queue for Python with pluggable storage
(PostgreSQL, Redis, SQLite, in-memory) and periodic scheduling."""

from shqaff.backends import (
    InMemoryBackend,
    RedisBackend,
    SQLAlchemyBackend,
    TaskBackend,
    TaskRecord,
    as_backend,
    create_backend,
)
from shqaff.consumer import Consumer, TaskContext
from shqaff.db import Base, SessionLocal, get_db, init_db
from shqaff.event_loop import backoff_delay, process_once, process_tasks
from shqaff.fsm import TaskStateMachine
from shqaff.models import TaskQueue
from shqaff.producer import create_task
from shqaff.registry import consumer_registry, register_consumer
from shqaff.repository import TaskRepository
from shqaff.scheduler import Schedule, Scheduler, create_scheduler, run_scheduler
from shqaff.status import TaskStatus
from shqaff.task import Task

__version__ = "0.2.1"

__all__ = [
    "__version__",
    "Base",
    "Consumer",
    "InMemoryBackend",
    "RedisBackend",
    "SQLAlchemyBackend",
    "Schedule",
    "Scheduler",
    "SessionLocal",
    "Task",
    "TaskBackend",
    "TaskContext",
    "TaskQueue",
    "TaskRecord",
    "TaskRepository",
    "TaskStateMachine",
    "TaskStatus",
    "as_backend",
    "backoff_delay",
    "consumer_registry",
    "create_backend",
    "create_scheduler",
    "create_task",
    "get_db",
    "init_db",
    "process_once",
    "process_tasks",
    "register_consumer",
    "run_scheduler",
]
