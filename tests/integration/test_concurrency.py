"""Concurrent workers on one queue never claim or run a task twice."""

import threading
from collections import Counter

from shqaff.consumer import Consumer
from shqaff.event_loop import process_once
from shqaff.registry import register_consumer
from shqaff.status import TaskStatus

WORKERS = 6
TASKS = 120


def _drain_in_parallel(backend_factory, batch_size):
    claimed = []
    lock = threading.Lock()
    workers = [backend_factory() for _ in range(WORKERS)]
    start = threading.Barrier(WORKERS)

    def worker(backend):
        start.wait()
        while True:
            batch = backend.claim_pending(batch_size)
            if not batch:
                return
            with lock:
                claimed.extend(t.id for t in batch)

    threads = [threading.Thread(target=worker, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return claimed


def test_parallel_claims_are_disjoint_and_complete(backend_factory):
    producer = backend_factory()
    ids = [producer.create(task_name=f"t{i}", consumer="c").id for i in range(TASKS)]

    claimed = _drain_in_parallel(backend_factory, batch_size=7)

    duplicates = [i for i, n in Counter(claimed).items() if n > 1]
    assert duplicates == []
    assert sorted(claimed) == ids
    assert producer.count(status=TaskStatus.IN_PROGRESS) == TASKS
    assert producer.count(status=TaskStatus.PENDING) == 0


class CountingConsumer(Consumer):
    name = "count"
    runs = Counter()
    lock = threading.Lock()

    def run(self, payload: dict) -> None:
        with CountingConsumer.lock:
            CountingConsumer.runs[payload["n"]] += 1


def test_parallel_event_loops_run_each_task_exactly_once(backend_factory):
    CountingConsumer.runs = Counter()
    register_consumer(CountingConsumer)
    producer = backend_factory()
    for n in range(TASKS):
        producer.create(task_name="job", consumer="count", payload={"n": n})

    workers = [backend_factory() for _ in range(WORKERS)]

    def loop(backend):
        while process_once(backend, batch_size=5):
            pass

    threads = [threading.Thread(target=loop, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert CountingConsumer.runs == Counter(range(TASKS))
    assert producer.count(status=TaskStatus.DONE) == TASKS
