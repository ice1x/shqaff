"""The scheduler (#8) against real PostgreSQL and Redis: the shared contract,
concurrent schedulers, and a scheduled task run by a worker."""

import threading
from collections import Counter
from datetime import timedelta

import pytest

from shqaff.consumer import Consumer
from shqaff.event_loop import process_once
from shqaff.registry import register_consumer
from shqaff.scheduler import create_scheduler
from shqaff.status import TaskStatus
from tests.scheduler_contract import T0, SchedulerContract

SCHEDULERS = 6
SCHEDULES = 25


class TestRealScheduler(SchedulerContract):
    @pytest.fixture
    def tasks(self, backend):
        return backend

    @pytest.fixture
    def scheduler(self, tasks):
        return create_scheduler(tasks)


def test_concurrent_schedulers_enqueue_each_run_once(backend_factory):
    """Several schedulers, each on its own connection, tick the same moment
    over and over: every due schedule yields exactly one task per period."""
    setup = create_scheduler(backend_factory())
    for i in range(SCHEDULES):
        setup.add(f"s{i:02d}", task_name=f"t{i}", consumer="c", every=60, start_at=T0)

    schedulers = [create_scheduler(backend_factory()) for _ in range(SCHEDULERS)]
    created = []
    lock = threading.Lock()
    start = threading.Barrier(SCHEDULERS)

    def run(sched):
        start.wait()
        for period in range(3):
            now = T0 + timedelta(seconds=60 * period + 1)
            for _ in range(3):
                got = sched.tick(now=now)
                with lock:
                    created.extend((t.task_name, period) for t in got)
            start.wait()

    threads = [threading.Thread(target=run, args=(s,)) for s in schedulers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)

    counts = Counter(created)
    assert [k for k, n in counts.items() if n > 1] == []
    assert len(created) == SCHEDULES * 3
    assert setup.backend.count(status=TaskStatus.PENDING) == SCHEDULES * 3


class ReportConsumer(Consumer):
    name = "monthly_report"
    seen = []

    def run(self, payload: dict) -> None:
        ReportConsumer.seen.append(payload["month"])


def test_scheduled_task_is_run_by_a_worker(backend_factory):
    ReportConsumer.seen = []
    register_consumer(ReportConsumer)
    scheduler = create_scheduler(backend_factory())
    worker = backend_factory()
    scheduler.add(
        "report",
        task_name="monthly_report",
        consumer="monthly_report",
        every=timedelta(days=30),
        payload={"month": "2026-12"},
        start_at=T0,
    )

    assert len(scheduler.tick(now=T0)) == 1
    assert process_once(worker) == 1
    assert ReportConsumer.seen == ["2026-12"]
    assert worker.count(status=TaskStatus.DONE) == 1

    assert scheduler.tick(now=T0 + timedelta(days=1)) == []
    assert process_once(worker) == 0
