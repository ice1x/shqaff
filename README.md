# 🗄️ shqaff

[![PyPI version](https://img.shields.io/pypi/v/shqaff)](https://pypi.org/project/shqaff/)
[![Python versions](https://img.shields.io/pypi/pyversions/shqaff)](https://pypi.org/project/shqaff/)
[![Tests](https://github.com/ice1x/shqaff/actions/workflows/tests.yml/badge.svg)](https://github.com/ice1x/shqaff/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/ice1x/shqaff/blob/main/LICENSE)

A lightweight task queue for Python with pluggable storage — PostgreSQL, Redis,
SQLite or in-memory — behind one backend-agnostic API, and a finite state
machine for reliable task lifecycle management.

## Features

- Storage-agnostic `TaskBackend` layer; pick the store with a URL
- PostgreSQL backend with row-level locking (`SELECT ... FOR UPDATE SKIP LOCKED`)
- Redis backend with an atomic Lua claim script (`pip install shqaff[redis]`)
- Atomic claiming: concurrent workers never run the same task twice
- FIFO: tasks are claimed oldest first
- Retries with exponential backoff and a max retry limit
- Optional task context for consumers (id, name, attempt number)
- Periodic tasks: an opt-in scheduler that enqueues a task every interval
- Finite state machine for task transitions: `pending -> in_progress -> done | failed`
- Minimal dependencies: SQLAlchemy, psycopg2, transitions (plus `redis`, optional)

## Installation

```bash
pip install shqaff               # PostgreSQL / SQLite
pip install "shqaff[redis]"      # + Redis backend
pip install "shqaff[dev]"        # development tools
```

## Quick Start

### 1. Start a store

PostgreSQL:

```bash
docker run -d --name shqaff-db -p 5432:5432 \
  -e POSTGRES_DB=shqaff -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres \
  postgres:15
```

or Redis:

```bash
docker run -d --name shqaff-redis -p 6379:6379 redis:7-alpine
```

### 2. Define a Consumer

A consumer processes the tasks enqueued for its `name`. Subclass `Consumer`,
implement `name` and `run()`, and register it:

```python
from shqaff import Consumer, register_consumer


class EmailConsumer(Consumer):
    name = "send_email"

    def run(self, payload: dict) -> None:
        print(f"Sending email to {payload['to']}: {payload['subject']}")


register_consumer(EmailConsumer)
```

### 3. Create Tasks

```python
from shqaff import create_backend, create_task

backend = create_backend("postgresql+psycopg2://postgres:postgres@localhost/shqaff")
# backend = create_backend("redis://localhost:6379/0")

create_task(
    backend,
    task_name="welcome_email",
    consumer="send_email",
    payload={"to": "user@example.com", "subject": "Welcome!"},
    max_retries=3,
)
```

`create_backend` prepares storage by default: it creates the table (or
upgrades one made by an older shqaff), or pings Redis.

### 4. Process Tasks

```python
from shqaff import process_once, process_tasks

# Poll forever: run a batch, sleep poll_interval seconds, repeat
process_tasks(backend, poll_interval=2, batch_size=10)

# Or, cron-style: run one batch and return how many tasks ran
process_once(backend, batch_size=10)
```

## Full Working Example

```python
import os
from dataclasses import asdict, dataclass

from shqaff import (
    Consumer,
    TaskContext,
    create_backend,
    create_task,
    process_tasks,
    register_consumer,
)


@dataclass
class OrderPayload:
    order_id: int
    items: list[str]


class OrderConsumer(Consumer):
    name = "process_order"

    def run(self, payload: dict, task: TaskContext) -> None:
        order = OrderPayload(**payload)
        print(f"[{task.task_name} #{task.id}, attempt {task.attempt}/{task.max_retries}] "
              f"order {order.order_id}: {order.items}")


if __name__ == "__main__":
    backend = create_backend(os.getenv("SHQAFF_DATABASE_URL", "sqlite:///tasks.sqlite"))
    register_consumer(OrderConsumer)

    create_task(
        backend,
        task_name="new_order",
        consumer="process_order",
        payload=asdict(OrderPayload(order_id=42, items=["widget", "gadget"])),
    )

    process_tasks(backend, poll_interval=2)
```

## Storage Backends

Everything above storage (producer, event loop, CLI) talks to the abstract
`TaskBackend` and works with plain `TaskRecord` values. Choose an
implementation by URL:

| URL scheme | Backend | Notes |
|---|---|---|
| `postgresql+psycopg2://` (any SQLAlchemy URL) | `SQLAlchemyBackend` | Claims with `FOR UPDATE SKIP LOCKED` |
| `sqlite:///path.sqlite` | `SQLAlchemyBackend` | Single process; good for tests and small tools |
| `redis://`, `rediss://`, `unix://` | `RedisBackend` | Atomic Lua claim; single node, not Redis Cluster |
| `memory://` | `InMemoryBackend` | Process-local, no persistence |

`create_backend("redis://...", prefix="jobs")` keeps a queue's keys under its
own prefix (default `shqaff`), so several queues can share one Redis.

The backend API:

```python
from shqaff import TaskStatus

task = backend.create(task_name="t", consumer="c", payload={"a": 1}, max_retries=3)
backend.get(task.id)
backend.list(status=TaskStatus.PENDING, limit=20, offset=0)
backend.count(status=TaskStatus.PENDING)
backend.update(task.id, payload={"a": 2})
backend.set_status(task.id, TaskStatus.DONE)
backend.delete(task.id)

# worker side: atomically move up to N due pending tasks to in_progress
for record in backend.claim_pending(10, consumers=["send_email"]):
    record.status = TaskStatus.DONE.value
    backend.save(record)
```

Records are detached values: change one, then `backend.save(record)`.

### Sessions (backward compatibility)

`create_task`, `process_once` and `process_tasks` still accept a SQLAlchemy
`Session` (e.g. `SessionLocal()` from `shqaff.db`), which is wrapped in a
`SQLAlchemyBackend`. Given a session, `create_task` returns the ORM `TaskQueue`
row attached to it, as before (change it and `commit()`, or `delete()` it);
given a backend, it returns a `TaskRecord`.

`TaskRepository` is the ORM-level CRUD layer `SQLAlchemyBackend` is built on;
it works on the `Session` you pass in and returns `TaskQueue` rows:

```python
from shqaff import SessionLocal, TaskRepository, TaskStatus, init_db

init_db()
repo = TaskRepository(SessionLocal())
task = repo.create(task_name="welcome_email", consumer="send_email", payload={"to": "a@b.c"})
repo.list(status=TaskStatus.PENDING, limit=20)
```

### Writing a backend

Subclass `TaskBackend` and implement `create`, `get`, `list`, `count`,
`_write`, `delete` and `claim_pending`, then run it through the shared
behavioural contract in `tests/contract.py`.

## Consumers and Task Context

`run(self, payload)` gets the task's payload. Declare a `task` parameter (or
`**kwargs`) to also get a read-only `TaskContext`:

```python
class IngestConsumer(Consumer):
    name = "ingest"

    def run(self, payload: dict, task: TaskContext) -> None:
        log.info("%s (task %s), attempt %s/%s", task.task_name, task.id,
                 task.attempt, task.max_retries)
```

| Field | Meaning |
|---|---|
| `id` | Task id |
| `task_name` | The name given to `create_task` |
| `attempt` | 1 on the first run, 2 on the first retry, ... |
| `max_retries` | Attempts allowed before the task fails |

A worker claims only tasks whose consumer it has registered. Tasks for any other
consumer stay `pending` for a worker that has it, and never take a slot in this
worker's batch. A misspelt consumer name therefore shows up as tasks that stay
pending: check with `shqaff list --status pending`.

## Task Lifecycle and Retries

```
pending ──claim──> in_progress ──succeed()──> done
   ▲                    │
   └── retry (backoff) ─┤
                        └──fail()──> failed   (after max_retries attempts)
```

- **pending**: queued; claimed oldest first once due
- **in_progress**: claimed by a worker, consumer running
- **done**: completed successfully
- **failed**: used up `max_retries` attempts

When `run` raises, the task's `retries` grows by one and `error` keeps the
message. Until `retries` reaches `max_retries` the task goes back to `pending`
with `next_attempt_at` set, and is not claimed before then:

```
delay = min(max_retry_delay, retry_delay * 2 ** (retries - 1))
```

Defaults: `retry_delay=60` and `max_retry_delay=3600` seconds, so attempts come
1, 2, 4, ... minutes apart. Pass them to `process_once` / `process_tasks`;
`retry_delay=0` retries on the next poll. A waiting retry keeps its FIFO place
but does not hold up the tasks behind it.

Failures are logged as warnings on the `shqaff` logger.

**Known limitation:** a task stays `in_progress` if its worker dies while
running it; nothing puts it back to `pending` automatically. Reset such tasks
with `shqaff update <id> --status pending`.

## Periodic Tasks

The scheduler enqueues a task every interval. It only enqueues: workers run
the tasks as usual. Schedules live in the same store as the tasks (the
`task_schedule` table, or Redis keys under the backend's prefix) and work on
every backend.

```python
from datetime import datetime, timedelta, timezone

from shqaff import create_backend, create_scheduler

backend = create_backend("postgresql+psycopg2://postgres:postgres@localhost:5432/shqaff")
scheduler = create_scheduler(backend)

scheduler.add(
    "radar-etl",                       # unique name
    task_name="radar_etl",
    consumer="radar_etl",
    every=timedelta(days=1),           # or seconds: 86400
    payload={"source": "reviews"},
    start_at=datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc),  # default: now
)

scheduler.run(tick=1.0)                # check once a second, until stopped
```

- **Re-declaring is safe.** `add` with an existing name updates the
  definition but keeps the next run and the paused state, unless you pass
  `start_at` or `enabled`. An app can declare its schedules at every start.
- **Missed runs are coalesced.** After downtime one task is enqueued, not one
  per missed period, and the schedule keeps its phase: a daily schedule that
  started at 03:00 next runs at 03:00 again.
- **Several schedulers can run at once.** Each due run is enqueued exactly
  once. The new task and the schedule's next run are written in one atomic
  step: a transaction on SQL, a Lua script on Redis.
- `scheduler.tick()` checks once and returns the new tasks.
  `pause(name)` / `resume(name)` stop and restart a schedule; `get`, `list`
  and `delete` do the rest.
- `run_scheduler(backend_or_session, tick=1.0, stop=event)` runs the loop
  in a thread or process of its own. A failing tick is logged and retried.

Intervals are fixed in seconds; there is no cron syntax. For "every day at
03:00", use `every=timedelta(days=1)` with `start_at` at 03:00 UTC.

## Upgrading

### From 0.1.0 to 0.2.0

0.2.0 adds the scheduler and its `task_schedule` table; `task_queue` is
unchanged. `init_db()`, `create_backend(url)`, `backend.init()` and
`shqaff init-db` create the table on an existing database. Run one of them
once before you start a scheduler. Redis needs no migration.

### From 0.0.3 to 0.1.0

0.1.0 adds a nullable `next_attempt_at` column to `task_queue`.
The same calls add it to an existing table (`ALTER TABLE ... ADD COLUMN`);
existing rows keep working. Run one of them once after upgrading, before
workers start. Upgrading from 0.0.3 straight to 0.2.0 needs the same single
call: it adds the column and creates the table.

## Command-Line Interface

Installing the package exposes a `shqaff` command with CRUD over the queue:

```bash
shqaff init-db
shqaff create --task-name welcome_email --consumer send_email --payload '{"to": "a@b.c"}'
shqaff list --status pending
shqaff get 1
shqaff update 1 --status done
shqaff delete 1

shqaff --database-url redis://localhost:6379/0 --redis-prefix jobs list

# periodic tasks
shqaff schedule add nightly --task-name etl --consumer radar --every 86400 \
    --start-at 2026-01-01T03:00:00+00:00 --payload '{"region": "eu"}'
shqaff schedule list
shqaff schedule pause nightly
shqaff schedule resume nightly
shqaff schedule delete nightly
shqaff scheduler            # run the scheduler (--tick 1.0, --once)
```

The storage URL comes from `--database-url` (alias `--backend-url`), else
`SHQAFF_DATABASE_URL`, else the `SHAQAFF_DB_*` variables below.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `SHQAFF_DATABASE_URL` | — | Storage URL for the CLI and `main.py` (any backend) |
| `SHAQAFF_DB_HOST` | `localhost` | PostgreSQL host (default URL, `shqaff.db`) |
| `SHAQAFF_DB_PORT` | `5432` | PostgreSQL port |
| `SHAQAFF_DB_NAME` | `shqaff` | Database name |
| `SHAQAFF_DB_USER` | `postgres` | Database user |
| `SHAQAFF_DB_PASS` | *(empty)* | Database password |

The `SHAQAFF_DB_*` names are spelt with `SHAQAFF` (historical) and build the
default `postgresql+psycopg2://` URL used by `shqaff.db.SessionLocal`.

## Docker

The development stack runs the demo (`main.py`) against PostgreSQL:

```bash
docker compose up -d db       # Start PostgreSQL
docker compose up shqaff      # Run the demo app
```

`main.py` uses `SHQAFF_DATABASE_URL` when it is set, so the demo can run on any
backend, e.g. a Redis you start yourself.

## Testing

The suite spans unit, contract, fuzz (Hypothesis), end-to-end and integration
layers. One behavioural contract (`tests/contract.py`) runs against every
backend: in-memory, SQLite and fakeredis in the unit run, real PostgreSQL and
Redis in the integration run (`tests/integration/`, which also covers
concurrent workers, schema upgrades and the CLI).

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
