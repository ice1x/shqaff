"""CLI for schedules (#8): ``shqaff schedule ...`` and ``shqaff scheduler``,
driven end-to-end against a temp SQLite file."""

import json

import pytest

from shqaff.cli import main


@pytest.fixture
def db_url(tmp_path):
    return f"sqlite:///{tmp_path/'cli.sqlite'}"


def run(db_url, *args, capsys):
    code = main(["--database-url", db_url, *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def add(db_url, capsys, name="nightly", *extra):
    return run(
        db_url,
        "schedule", "add", name,
        "--task-name", "etl",
        "--consumer", "radar",
        "--every", "86400",
        "--payload", '{"region": "eu"}',
        "--start-at", "2026-12-01T03:00:00+00:00",
        *extra,
        capsys=capsys,
    )


def test_schedule_add_get_list(db_url, capsys):
    code, out, _ = add(db_url, capsys)
    assert code == 0
    sched = json.loads(out)
    assert sched["name"] == "nightly"
    assert sched["interval"] == 86400.0
    assert sched["payload"] == {"region": "eu"}
    assert sched["enabled"] is True
    assert sched["next_run_at"].startswith("2026-12-01T03:00:00")

    code, out, _ = run(db_url, "schedule", "get", "nightly", capsys=capsys)
    assert code == 0 and json.loads(out)["consumer"] == "radar"

    add(db_url, capsys, "another")
    code, out, _ = run(db_url, "schedule", "list", capsys=capsys)
    assert [s["name"] for s in json.loads(out)] == ["another", "nightly"]


def test_schedule_pause_resume_delete(db_url, capsys):
    add(db_url, capsys)
    code, out, _ = run(db_url, "schedule", "pause", "nightly", capsys=capsys)
    assert code == 0 and json.loads(out)["enabled"] is False
    code, out, _ = run(db_url, "schedule", "resume", "nightly", capsys=capsys)
    assert code == 0 and json.loads(out)["enabled"] is True
    code, out, _ = run(db_url, "schedule", "delete", "nightly", capsys=capsys)
    assert code == 0 and "nightly" in out
    code, _, err = run(db_url, "schedule", "get", "nightly", capsys=capsys)
    assert code == 1 and "not found" in err


@pytest.mark.parametrize("action", ["get", "pause", "resume", "delete"])
def test_schedule_missing_name(db_url, capsys, action):
    code, _, err = run(db_url, "schedule", action, "nope", capsys=capsys)
    assert code == 1 and "not found" in err


def test_schedule_add_paused(db_url, capsys):
    code, out, _ = add(db_url, capsys, "nightly", "--paused")
    assert code == 0 and json.loads(out)["enabled"] is False


@pytest.mark.parametrize(
    "bad",
    [
        ["--every", "0"],
        ["--payload", "[1]"],
        ["--start-at", "yesterday"],
    ],
)
def test_schedule_add_rejects_bad_input(db_url, capsys, bad):
    code, _, err = add(db_url, capsys, "nightly", *bad)
    assert code == 2 and "Error" in err


def test_scheduler_once_enqueues_due_tasks(db_url, capsys):
    add(db_url, capsys)  # start_at is in the past: due now
    code, out, _ = run(db_url, "scheduler", "--once", capsys=capsys)
    assert code == 0
    assert "1 task" in out

    code, out, _ = run(db_url, "list", "--status", "pending", capsys=capsys)
    (task,) = json.loads(out)
    assert task["task_name"] == "etl"
    assert task["payload"] == {"region": "eu"}

    code, out, _ = run(db_url, "scheduler", "--once", capsys=capsys)
    assert "0 task" in out


def test_scheduler_rejects_negative_tick(db_url, capsys):
    code, _, err = run(db_url, "scheduler", "--tick", "-1", "--once", capsys=capsys)
    assert code == 2 and "Error" in err
