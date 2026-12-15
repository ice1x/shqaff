# 🗄️ shqaff

[![PyPI version](https://img.shields.io/pypi/v/shqaff)](https://pypi.org/project/shqaff/)
[![Python versions](https://img.shields.io/pypi/pyversions/shqaff)](https://pypi.org/project/shqaff/)
[![Tests](https://github.com/ice1x/shqaff/actions/workflows/tests.yml/badge.svg)](https://github.com/ice1x/shqaff/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/ice1x/shqaff/blob/main/LICENSE)

A lightweight task queue for Python with pluggable storage — PostgreSQL, Redis, SQLite or in-memory — behind one backend-agnostic API, and a finite state machine for reliable task lifecycle management.

## Features

- Storage-agnostic `TaskBackend` layer; pick the store with a URL
- PostgreSQL backend with row-level locking (`SELECT ... FOR UPDATE SKIP LOCKED`)
- Redis backend with an atomic Lua claim script (`pip install shqaff[redis]`)
- Atomic claiming: concurrent workers never run the same task twice
- Finite state machine for task transitions: `pending -> in_progress -> done | failed`
- Configurable retry logic with max retry limits
- Simple consumer registration pattern
- Minimal dependencies: SQLAlchemy, psycopg2, transitions

## Installation

```bash
pip install shqaff
```

For the Redis backend:

```bash
pip install "shqaff[redis]"
```

For development:

```bash
pip install shqaff[dev]
```

## Quick Start

### 1. Start PostgreSQL

Using Docker:

```bash
docker run -d --name shqaff-db \
  -e POSTGRES_DB=shqaff \
  -e POSTGRES_USER=postgres \
  -e POSTGRES_PASSWORD=postgres \
  -p 5432:5432 \
  postgres:15
```

### 2. Define a Consumer

A consumer is a class that processes tasks. Subclass `Consumer` and implement the `name` property and `run()` method:

```python
from shqaff.consumer import Consumer
from shqaff.registry import register_consumer

class EmailConsumer(Consumer):

    @property
    def name(self) -> str:
        return "send_email"

    def run(self, payload: dict) -> None:
        to = payload["to"]
        subject = payload["subject"]
        body = payload["body"]
        print(f"Sending email to {to}: {subject}")
        # ... actual email sending logic here

register_consumer(EmailConsumer)
```

### 3. Create Tasks

```python
from shqaff.db import init_db, SessionLocal
from shqaff.producer import create_task

# Initialize the database tables
init_db()

db = SessionLocal()

# Enqueue a task
create_task(
    db=db,
    task_name="welcome_email",
    consumer="send_email",
    payload={
        "to": "user@example.com",
        "subject": "Welcome!",
        "body": "Thanks for signing up.",
    },
    max_retries=3,
)
```

### 4. Process Tasks

```python
from shqaff.event_loop import process_tasks

# Poll the database and process pending tasks
# This runs an infinite loop with a configurable interval
process_tasks(db=db, poll_interval=2, batch_size=10)
```

### Single-batch Processing

For cron-style execution, process one batch and exit:

```python
from shqaff.event_loop import process_once

process_once(db=db, batch_size=10)
```

## Full Working Example

```python
from dataclasses import asdict, dataclass

from shqaff.consumer import Consumer
from shqaff.db import init_db, SessionLocal
from shqaff.event_loop import process_tasks
from shqaff.producer import create_task
from shqaff.registry import register_consumer


@dataclass
class OrderPayload:
    order_id: int
    items: list[str]


class OrderConsumer(Consumer):

    @property
    def name(self) -> str:
        return "process_order"

    def run(self, payload: dict) -> None:
        order = OrderPayload(**payload)
        print(f"Processing order #{order.order_id}: {order.items}")


if __name__ == "__main__":
    init_db()
    register_consumer(OrderConsumer)

    db = SessionLocal()
    create_task(
        db=db,
        task_name="new_order",
        consumer="process_order",
        payload=asdict(OrderPayload(order_id=42, items=["widget", "gadget"])),
    )

    # Process tasks every 2 seconds
    process_tasks(db=db, poll_interval=2)
```

## Storage Backends

Everything above storage (producer, event loop, CLI) talks to the abstract
`TaskBackend` and works with plain `TaskRecord` values. Choose an
implementation by URL:

```python
from shqaff import create_backend, create_task, process_once

backend = create_backend("postgresql+psycopg2://postgres:postgres@localhost/shqaff")
# backend = create_backend("redis://localhost:6379/0", prefix="jobs")
# backend = create_backend("sqlite:///tasks.sqlite")
# backend = create_backend("memory://")

create_task(backend, task_name="welcome", consumer="send_email", payload={"to": "a@b.c"})
process_once(backend, batch_size=10)
```

| URL scheme | Backend | Notes |
|---|---|---|
| `postgresql+psycopg2://` (any SQLAlchemy URL) | `SQLAlchemyBackend` | Claims with `FOR UPDATE SKIP LOCKED` |
| `sqlite://` | `SQLAlchemyBackend` | Single process; good for tests |
| `redis://`, `rediss://`, `unix://` | `RedisBackend` | Atomic Lua claim; single node, not Redis Cluster |
| `memory://` | `InMemoryBackend` | Process-local, no persistence |

`create_task`, `process_once` and `process_tasks` also still accept a
SQLAlchemy `Session`. Given a session, `create_task` returns the ORM
`TaskQueue` row attached to it, as before (change it and `commit()`, or
`delete()` it); given a backend, it returns a detached `TaskRecord`, which you
persist with `backend.save(record)`.

The backend API:

```python
task = backend.create(task_name="t", consumer="c", payload={"a": 1}, max_retries=3)
backend.get(task.id)
backend.list(status=TaskStatus.PENDING, limit=20, offset=0)
backend.count(status=TaskStatus.PENDING)
backend.update(task.id, payload={"a": 2})
backend.set_status(task.id, TaskStatus.DONE)
backend.delete(task.id)

# worker side: atomically move up to N pending tasks to in_progress
for record in backend.claim_pending(10, consumers=["send_email"]):
    record.status = "done"
    backend.save(record)
```

Redis keys live under the backend's `prefix` (default `shqaff`):
`<prefix>:task:<id>` hashes, plus `<prefix>:ids` and `<prefix>:status:<status>`
sorted sets scored by id, which keep claiming FIFO.

To add a store, subclass `TaskBackend` and implement `create`, `get`, `list`,
`count`, `_write`, `delete` and `claim_pending`; run it through the shared
contract in `tests/contract.py`.

## Repository Layer (SQLAlchemy)

`TaskRepository` is the ORM-level CRUD layer that `SQLAlchemyBackend` is built on; it returns `TaskQueue` rows. It
holds no connection of its own — it operates on the `Session` you pass in, so it
works identically against PostgreSQL in production and SQLite in tests:

```python
from shqaff import SessionLocal, TaskRepository, TaskStatus

repo = TaskRepository(SessionLocal())

task = repo.create(task_name="welcome_email", consumer="send_email", payload={"to": "a@b.c"})
repo.get(task.id)
repo.list(status=TaskStatus.PENDING, limit=20)
repo.count(status=TaskStatus.PENDING)
repo.set_status(task.id, TaskStatus.DONE)
repo.delete(task.id)
```

## Command-Line Interface

Installing the package exposes a `shqaff` command with full CRUD over the queue:

```bash
shqaff init-db
shqaff create --task-name welcome_email --consumer send_email --payload '{"to": "a@b.c"}'
shqaff list --status pending
shqaff get 1
shqaff update 1 --status done
shqaff delete 1
```

Any backend URL works (`--database-url redis://localhost:6379/0 --redis-prefix jobs`).
The URL is resolved from the `--database-url` (alias `--backend-url`) option, the
`SHQAFF_DATABASE_URL` environment variable, or the `SHAQAFF_DB_*` configuration
variables, in that order.

## Task Lifecycle

Tasks follow a strict state machine:

```
pending ──start()──> in_progress ──succeed()──> done
                          │
                          └──fail()──> failed
```

- **pending**: Task is queued, waiting to be picked up (`claim_pending` performs `start()` atomically in storage)
- **in_progress**: A consumer is currently executing the task
- **done**: Task completed successfully
- **failed**: Task exceeded max retries and is permanently failed

When a task raises an exception during processing, it is retried (reset to `pending`) until `max_retries` is reached, at which point it transitions to `failed`.

## Configuration

Database connection is configured via environment variables:

| Variable | Default | Description |
|---|---|---|
| `SHAQAFF_DB_HOST` | `localhost` | PostgreSQL host |
| `SHAQAFF_DB_PORT` | `5432` | PostgreSQL port |
| `SHAQAFF_DB_NAME` | `shqaff` | Database name |
| `SHAQAFF_DB_USER` | `postgres` | Database user |
| `SHAQAFF_DB_PASS` | *(empty)* | Database password |

## Docker

Run the full stack with Docker Compose:

```bash
docker compose up -d db       # Start PostgreSQL
docker compose up shqaff      # Run the demo app
```

`main.py` reads `SHQAFF_DATABASE_URL`, so the demo runs on Redis too.

## Testing

The suite spans unit, contract, fuzz (Hypothesis), end-to-end and integration
layers. One behavioural contract (`tests/contract.py`) runs against every
backend: in-memory, SQLite and fakeredis in the unit run, real PostgreSQL and
Redis in the integration run (`tests/integration/`, which also covers
concurrent workers and the CLI).

```bash
pip install -e ".[dev]"

# Unit run, no services needed (PostgreSQL/Redis integration tests skip):
pytest tests/ --ignore tests/test_smoke.py --ignore tests/test_event_loop.py \
       --ignore tests/test_retry_logic.py --ignore tests/test_fail_after_max_retries.py
```

The full suite runs in its own Docker Compose stack, with throwaway PostgreSQL
and Redis and no host ports published:

```bash
docker compose -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from tests
docker compose -f docker-compose.test.yml down -v
```

To point the integration tests at servers of your own, set
`SHQAFF_TEST_POSTGRES_URL` and `SHQAFF_TEST_REDIS_URL` (the PostgreSQL table is
truncated before each test).

## License

MIT
