"""Behavioural contract every :class:`~shqaff.scheduler.Scheduler` must meet.

Like :mod:`tests.contract`, the mixin is not collected on its own: a test
module subclasses it and provides a ``scheduler`` fixture (a fresh scheduler
on an empty store) and a ``tasks`` fixture (the task backend it enqueues into).
"""

from datetime import datetime, timedelta, timezone

import pytest

from shqaff.backends import TaskRecord
from shqaff.scheduler import Schedule, Scheduler
from shqaff.status import TaskStatus

T0 = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)


def _spec(faker, **overrides):
    data = {
        "task_name": faker.slug(),
        "consumer": faker.word(),
        "every": 60,
        "payload": {"report": faker.word(), "n": faker.random_int()},
        "max_retries": faker.random_int(min=1, max=5),
        "start_at": T0,
    }
    data.update(overrides)
    return data


class SchedulerContract:
    """Mix into a ``Test*`` class that defines ``scheduler`` and ``tasks``."""

    # -- definitions ----------------------------------------------------
    def test_is_a_scheduler(self, scheduler):
        assert isinstance(scheduler, Scheduler)

    def test_add_returns_the_schedule(self, scheduler, faker):
        spec = _spec(faker)
        sched = scheduler.add("nightly", **spec)

        assert isinstance(sched, Schedule)
        assert sched.name == "nightly"
        assert sched.task_name == spec["task_name"]
        assert sched.consumer == spec["consumer"]
        assert sched.payload == spec["payload"]
        assert sched.max_retries == spec["max_retries"]
        assert sched.interval == 60.0
        assert sched.next_run_at == T0
        assert sched.enabled is True
        assert sched.last_enqueued_at is None

    def test_get_roundtrips_and_returns_none_for_missing(self, scheduler, faker):
        spec = _spec(faker, payload={"nested": {"a": [1, None]}, "ok": True})
        scheduler.add("a", **spec)

        got = scheduler.get("a")
        assert got.payload == spec["payload"]
        assert got.next_run_at == T0
        assert got.next_run_at.tzinfo is not None
        assert scheduler.get("missing") is None

    def test_every_accepts_a_timedelta(self, scheduler, faker):
        sched = scheduler.add("d", **_spec(faker, every=timedelta(days=1)))
        assert sched.interval == 86400.0

    @pytest.mark.parametrize("every", [0, -5, timedelta(0)])
    def test_every_must_be_positive(self, scheduler, faker, every):
        with pytest.raises(ValueError):
            scheduler.add("bad", **_spec(faker, every=every))
        assert scheduler.get("bad") is None

    def test_name_is_required(self, scheduler, faker):
        with pytest.raises(ValueError):
            scheduler.add("", **_spec(faker))

    def test_start_at_defaults_to_now(self, scheduler, faker):
        before = datetime.now(timezone.utc)
        sched = scheduler.add("now", **_spec(faker, start_at=None))
        after = datetime.now(timezone.utc)
        assert before - timedelta(seconds=1) <= sched.next_run_at <= after

    def test_naive_start_at_is_taken_as_utc(self, scheduler, faker):
        sched = scheduler.add("n", **_spec(faker, start_at=T0.replace(tzinfo=None)))
        assert sched.next_run_at == T0

    def test_list_is_ordered_by_name(self, scheduler, faker):
        for name in ["b", "c", "a"]:
            scheduler.add(name, **_spec(faker))
        assert [s.name for s in scheduler.list()] == ["a", "b", "c"]

    def test_delete(self, scheduler, faker):
        scheduler.add("gone", **_spec(faker))
        assert scheduler.delete("gone") is True
        assert scheduler.get("gone") is None
        assert scheduler.delete("gone") is False
        assert scheduler.tick(now=T0 + timedelta(hours=1)) == []

    def test_add_again_updates_but_keeps_next_run(self, scheduler, faker):
        """Apps declare their schedules on every start: that must not reset
        the cadence or fire the schedule again."""
        scheduler.add("job", **_spec(faker))
        scheduler.tick(now=T0)
        moved = scheduler.get("job").next_run_at

        updated = scheduler.add(
            "job", **_spec(faker, task_name="renamed", every=120, start_at=None)
        )
        assert updated.task_name == "renamed"
        assert updated.interval == 120.0
        assert updated.next_run_at == moved
        assert updated.last_enqueued_at == T0

    def test_add_again_with_start_at_moves_next_run(self, scheduler, faker):
        scheduler.add("job", **_spec(faker))
        later = T0 + timedelta(days=3)
        assert scheduler.add("job", **_spec(faker, start_at=later)).next_run_at == later

    # -- enqueueing -----------------------------------------------------
    def test_nothing_is_enqueued_before_next_run(self, scheduler, tasks, faker):
        scheduler.add("job", **_spec(faker))
        assert scheduler.tick(now=T0 - timedelta(seconds=1)) == []
        assert tasks.count() == 0

    def test_due_schedule_enqueues_one_task(self, scheduler, tasks, faker):
        spec = _spec(faker)
        scheduler.add("job", **spec)

        created = scheduler.tick(now=T0)

        assert len(created) == 1
        task = created[0]
        assert isinstance(task, TaskRecord)
        assert task.task_name == spec["task_name"]
        assert task.consumer == spec["consumer"]
        assert task.payload == spec["payload"]
        assert task.max_retries == spec["max_retries"]
        assert task.status == TaskStatus.PENDING.value
        stored = tasks.get(task.id)
        assert stored.payload == spec["payload"]
        assert tasks.count(status=TaskStatus.PENDING) == 1

    def test_tick_advances_next_run_by_the_interval(self, scheduler, faker):
        scheduler.add("job", **_spec(faker))
        scheduler.tick(now=T0 + timedelta(seconds=5))

        sched = scheduler.get("job")
        assert sched.next_run_at == T0 + timedelta(seconds=60)
        assert sched.last_enqueued_at == T0 + timedelta(seconds=5)

    def test_a_second_tick_in_the_same_period_enqueues_nothing(
        self, scheduler, tasks, faker
    ):
        scheduler.add("job", **_spec(faker))
        assert len(scheduler.tick(now=T0)) == 1
        assert scheduler.tick(now=T0 + timedelta(seconds=59)) == []
        assert len(scheduler.tick(now=T0 + timedelta(seconds=60))) == 1
        assert tasks.count() == 2

    def test_missed_runs_are_coalesced_and_the_phase_kept(
        self, scheduler, tasks, faker
    ):
        """After downtime one task is enqueued, not one per missed period,
        and the schedule stays on its grid (03:00 stays 03:00)."""
        scheduler.add("daily", **_spec(faker, every=timedelta(days=1)))

        created = scheduler.tick(now=T0 + timedelta(days=3, hours=5))

        assert len(created) == 1
        assert tasks.count() == 1
        assert scheduler.get("daily").next_run_at == T0 + timedelta(days=4)

    def test_tick_handles_several_schedules(self, scheduler, tasks, faker):
        scheduler.add("a", **_spec(faker, consumer="ca"))
        scheduler.add("b", **_spec(faker, consumer="cb", start_at=T0 + timedelta(hours=1)))
        scheduler.add("c", **_spec(faker, consumer="cc"))

        created = scheduler.tick(now=T0)

        assert sorted(t.consumer for t in created) == ["ca", "cc"]
        assert tasks.count() == 2

    def test_none_payload_is_kept(self, scheduler, faker):
        scheduler.add("p", **_spec(faker, payload=None))
        (task,) = scheduler.tick(now=T0)
        assert task.payload is None

    def test_each_task_gets_its_own_payload_copy(self, scheduler, tasks, faker):
        scheduler.add("p", **_spec(faker, payload={"items": [1]}))
        (task,) = scheduler.tick(now=T0)
        task.payload["items"].append(2)
        assert scheduler.get("p").payload == {"items": [1]}
        assert tasks.get(task.id).payload == {"items": [1]}

    # -- pause / resume -------------------------------------------------
    def test_paused_schedule_enqueues_nothing(self, scheduler, tasks, faker):
        scheduler.add("job", **_spec(faker))
        paused = scheduler.pause("job")

        assert paused.enabled is False
        assert scheduler.tick(now=T0 + timedelta(hours=1)) == []
        assert tasks.count() == 0

    def test_resume_runs_once_for_the_paused_time(self, scheduler, tasks, faker):
        scheduler.add("job", **_spec(faker))
        scheduler.pause("job")
        scheduler.tick(now=T0 + timedelta(hours=1))
        assert scheduler.resume("job").enabled is True

        assert len(scheduler.tick(now=T0 + timedelta(hours=2))) == 1
        assert tasks.count() == 1

    def test_add_disabled(self, scheduler, faker):
        sched = scheduler.add("off", **_spec(faker), enabled=False)
        assert sched.enabled is False
        assert scheduler.tick(now=T0) == []

    def test_pause_and_resume_missing_return_none(self, scheduler):
        assert scheduler.pause("missing") is None
        assert scheduler.resume("missing") is None

    def test_add_again_keeps_paused_state_unless_told(self, scheduler, faker):
        scheduler.add("job", **_spec(faker))
        scheduler.pause("job")
        assert scheduler.add("job", **_spec(faker)).enabled is False
        assert scheduler.add("job", **_spec(faker), enabled=True).enabled is True

    # -- records are values ---------------------------------------------
    def test_returned_schedules_are_detached(self, scheduler, faker):
        scheduler.add("job", **_spec(faker, payload={"a": 1}))
        got = scheduler.get("job")
        got.payload["a"] = 2
        got.enabled = False
        fresh = scheduler.get("job")
        assert fresh.payload == {"a": 1}
        assert fresh.enabled is True
