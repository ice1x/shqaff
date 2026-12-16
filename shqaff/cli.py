"""Command-line interface exposing CRUD operations over the task queue."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from typing import Any, Dict, Optional, Sequence

from shqaff import __version__
from shqaff.backends import TaskBackend, TaskRecord, create_backend, is_redis_url
from shqaff.config import DATABASE_URL
from shqaff.scheduler import Schedule, create_scheduler
from shqaff.status import TaskStatus


def _resolve_database_url(cli_value: Optional[str]) -> str:
    return cli_value or os.getenv("SHQAFF_DATABASE_URL") or DATABASE_URL


def _make_backend(database_url: str, prefix: Optional[str]) -> TaskBackend:
    # The key prefix only means something to Redis; SQL engines reject it.
    kwargs: Dict[str, Any] = {}
    if prefix and is_redis_url(database_url):
        kwargs["prefix"] = prefix
    return create_backend(database_url, **kwargs)


def _task_to_dict(task: TaskRecord) -> dict:
    return {
        "id": task.id,
        "task_name": task.task_name,
        "consumer": task.consumer,
        "payload": task.payload,
        "status": task.status,
        "retries": task.retries,
        "max_retries": task.max_retries,
        "error": task.error,
    }


def _schedule_to_dict(sched: Schedule) -> dict:
    data = sched.to_dict()
    for key in ("next_run_at", "last_enqueued_at"):
        if data[key] is not None:
            data[key] = data[key].isoformat()
    return data


def _parse_start_at(raw: Optional[str]) -> Optional[datetime]:
    if raw is None:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"--start-at is not an ISO 8601 datetime: {raw!r}") from exc


def _parse_payload(raw: Optional[str]) -> Optional[dict]:
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--payload is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("--payload must be a JSON object")
    return value


def _emit(data: Any, out) -> None:
    json.dump(data, out, indent=2, default=str)
    out.write("\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shqaff", description="Manage the shqaff task queue."
    )
    parser.add_argument("--version", action="version", version=f"shqaff {__version__}")
    parser.add_argument(
        "--database-url",
        "--backend-url",
        dest="database_url",
        default=None,
        help=(
            "Storage URL: a SQLAlchemy URL (postgresql+psycopg2://, sqlite://) "
            "or redis:// (defaults to $SHQAFF_DATABASE_URL or config)."
        ),
    )
    parser.add_argument(
        "--redis-prefix",
        default=None,
        help="Key prefix for the Redis backend (default: shqaff).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Prepare storage (create the task_queue table).")

    p_create = sub.add_parser("create", help="Enqueue a new task.")
    p_create.add_argument("--task-name", required=True)
    p_create.add_argument("--consumer", required=True)
    p_create.add_argument("--payload", default=None, help="JSON object payload.")
    p_create.add_argument("--max-retries", type=int, default=3)

    p_get = sub.add_parser("get", help="Show a single task by id.")
    p_get.add_argument("id", type=int)

    p_list = sub.add_parser("list", help="List tasks.")
    p_list.add_argument(
        "--status", choices=[s.value for s in TaskStatus], default=None
    )
    p_list.add_argument("--limit", type=int, default=None)
    p_list.add_argument("--offset", type=int, default=0)

    p_update = sub.add_parser("update", help="Update fields of a task.")
    p_update.add_argument("id", type=int)
    p_update.add_argument("--task-name", default=None)
    p_update.add_argument("--consumer", default=None)
    p_update.add_argument("--payload", default=None, help="JSON object payload.")
    p_update.add_argument("--max-retries", type=int, default=None)
    p_update.add_argument(
        "--status", choices=[s.value for s in TaskStatus], default=None
    )

    p_delete = sub.add_parser("delete", help="Delete a task by id.")
    p_delete.add_argument("id", type=int)

    p_sched = sub.add_parser("schedule", help="Manage periodic schedules.")
    sched_sub = p_sched.add_subparsers(dest="schedule_command", required=True)
    p_add = sched_sub.add_parser(
        "add", help="Create or update a schedule that enqueues a task every interval."
    )
    p_add.add_argument("name")
    p_add.add_argument("--task-name", required=True)
    p_add.add_argument("--consumer", required=True)
    p_add.add_argument("--every", type=float, required=True, help="Interval in seconds.")
    p_add.add_argument("--payload", default=None, help="JSON object payload.")
    p_add.add_argument("--max-retries", type=int, default=3)
    p_add.add_argument(
        "--start-at",
        default=None,
        help="First run, ISO 8601 (naive = UTC). Default: now for a new schedule.",
    )
    p_add.add_argument("--paused", action="store_true", help="Create it paused.")
    sched_sub.add_parser("list", help="List schedules.")
    for action, text in (
        ("get", "Show a schedule."),
        ("delete", "Delete a schedule."),
        ("pause", "Stop enqueueing for a schedule."),
        ("resume", "Enqueue for a paused schedule again."),
    ):
        sched_sub.add_parser(action, help=text).add_argument("name")

    p_run = sub.add_parser(
        "scheduler", help="Run the scheduler: enqueue due scheduled tasks."
    )
    p_run.add_argument(
        "--tick", type=float, default=1.0, help="Seconds between checks (default 1)."
    )
    p_run.add_argument("--once", action="store_true", help="Check once and exit.")

    return parser


def _schedule_command(repo: TaskBackend, args: Any, out: Any, err: Any) -> int:
    scheduler = create_scheduler(repo)
    action = args.schedule_command
    if action == "add":
        sched = scheduler.add(
            args.name,
            task_name=args.task_name,
            consumer=args.consumer,
            every=args.every,
            payload=_parse_payload(args.payload),
            max_retries=args.max_retries,
            start_at=_parse_start_at(args.start_at),
            enabled=False if args.paused else None,
        )
        _emit(_schedule_to_dict(sched), out)
        return 0
    if action == "list":
        _emit([_schedule_to_dict(s) for s in scheduler.list()], out)
        return 0
    if action == "delete":
        if scheduler.delete(args.name):
            out.write(f"Deleted schedule {args.name}.\n")
            return 0
        err.write(f"Schedule {args.name} not found.\n")
        return 1
    found = {
        "get": scheduler.get,
        "pause": scheduler.pause,
        "resume": scheduler.resume,
    }[action](args.name)
    if found is None:
        err.write(f"Schedule {args.name} not found.\n")
        return 1
    _emit(_schedule_to_dict(found), out)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    out = sys.stdout
    err = sys.stderr

    database_url = _resolve_database_url(args.database_url)

    repo = _make_backend(database_url, args.redis_prefix)
    try:
        if args.command == "init-db":
            out.write("Database initialized.\n")
            return 0

        if args.command == "create":
            payload = _parse_payload(args.payload)
            task = repo.create(
                task_name=args.task_name,
                consumer=args.consumer,
                payload=payload,
                max_retries=args.max_retries,
            )
            _emit(_task_to_dict(task), out)
            return 0

        if args.command == "get":
            found = repo.get(args.id)
            if found is None:
                err.write(f"Task {args.id} not found.\n")
                return 1
            _emit(_task_to_dict(found), out)
            return 0

        if args.command == "list":
            tasks = repo.list(
                status=args.status, limit=args.limit, offset=args.offset
            )
            _emit([_task_to_dict(t) for t in tasks], out)
            return 0

        if args.command == "update":
            fields = {}
            if args.task_name is not None:
                fields["task_name"] = args.task_name
            if args.consumer is not None:
                fields["consumer"] = args.consumer
            if args.payload is not None:
                fields["payload"] = _parse_payload(args.payload)
            if args.max_retries is not None:
                fields["max_retries"] = args.max_retries
            if args.status is not None:
                fields["status"] = args.status
            if not fields:
                err.write("Nothing to update: provide at least one field.\n")
                return 2
            updated = repo.update(args.id, **fields)
            if updated is None:
                err.write(f"Task {args.id} not found.\n")
                return 1
            _emit(_task_to_dict(updated), out)
            return 0

        if args.command == "schedule":
            return _schedule_command(repo, args, out, err)

        if args.command == "scheduler":
            scheduler = create_scheduler(repo)
            try:
                count = scheduler.run(tick=args.tick, max_ticks=1 if args.once else None)
            except KeyboardInterrupt:  # pragma: no cover - interactive
                return 0
            out.write(f"Enqueued {count} task(s).\n")
            return 0

        if args.command == "delete":
            if repo.delete(args.id):
                out.write(f"Deleted task {args.id}.\n")
                return 0
            err.write(f"Task {args.id} not found.\n")
            return 1
    except ValueError as exc:
        err.write(f"Error: {exc}\n")
        return 2
    finally:
        repo.close()

    return 0  # pragma: no cover - argparse guarantees a known command


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
