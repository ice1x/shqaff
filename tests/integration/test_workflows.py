"""Realistic queue workflows end to end on real PostgreSQL and Redis."""

import json

import pytest

from shqaff.backends import create_backend
from shqaff.cli import main
from shqaff.consumer import Consumer
from shqaff.event_loop import process_once
from shqaff.producer import create_task
from shqaff.registry import register_consumer
from shqaff.status import TaskStatus


class IngestConsumer(Consumer):
    name = "ingest"
    log: list = []

    def run(self, payload: dict) -> None:
        IngestConsumer.log.append(("ingest", payload["order_id"]))


class FlakyNotifier(Consumer):
    """Fails on its first attempt for every order, then succeeds."""

    name = "notify"
    attempts: dict = {}

    def run(self, payload: dict) -> None:
        n = FlakyNotifier.attempts.get(payload["order_id"], 0) + 1
        FlakyNotifier.attempts[payload["order_id"]] = n
        if n == 1:
            raise ConnectionError("smtp unavailable")
        IngestConsumer.log.append(("notify", payload["order_id"]))


class BrokenExporter(Consumer):
    name = "export"

    def run(self, payload: dict) -> None:
        raise ValueError("bad schema")


@pytest.fixture(autouse=True)
def _reset():
    IngestConsumer.log = []
    FlakyNotifier.attempts = {}


def test_order_pipeline_with_retries_and_permanent_failure(backend, faker):
    for c in (IngestConsumer, FlakyNotifier, BrokenExporter):
        register_consumer(c)
    orders = [faker.unique.random_int(min=1000, max=9999) for _ in range(3)]

    for order_id in orders:
        create_task(backend, "order", "ingest", {"order_id": order_id})
        create_task(backend, "mail", "notify", {"order_id": order_id}, max_retries=3)
    export = create_task(backend, "csv", "export", {"day": faker.date()}, max_retries=2)

    rounds = 0
    while process_once(backend, batch_size=4, retry_delay=0):
        rounds += 1
        assert rounds < 20, "queue did not drain"

    assert backend.count(status=TaskStatus.DONE) == 6
    assert backend.count(status=TaskStatus.PENDING) == 0
    failed = backend.get(export.id)
    assert (failed.status, failed.retries) == (TaskStatus.FAILED.value, 2)
    assert "bad schema" in failed.error
    # ingest ran first for each order, in enqueue order
    ingested = [o for kind, o in IngestConsumer.log if kind == "ingest"]
    assert ingested == orders
    assert all(FlakyNotifier.attempts[o] == 2 for o in orders)


def test_unknown_consumer_tasks_wait_for_a_capable_worker(backend):
    register_consumer(IngestConsumer)
    waiting = create_task(backend, "later", "nobody-yet", {})
    create_task(backend, "now", "ingest", {"order_id": 1})

    assert process_once(backend) == 1
    assert backend.get(waiting.id).status == TaskStatus.PENDING.value


@pytest.fixture(params=["postgres", "redis"])
def service_url(request):
    name = "postgres_url" if request.param == "postgres" else "redis_url"
    return request.getfixturevalue(name)


def test_cli_crud_against_real_service(service_url, capsys, pg_factory_or_none):
    def run(*args):
        code = main(["--database-url", service_url, "--redis-prefix", "cli-it", *args])
        return code, capsys.readouterr()

    assert run("init-db")[0] == 0
    code, out = run("create", "--task-name", "t", "--consumer", "c", "--payload", '{"a": 1}')
    assert code == 0
    task_id = json.loads(out.out)["id"]

    code, out = run("update", str(task_id), "--status", "done")
    assert json.loads(out.out)["status"] == "done"
    code, out = run("list", "--status", "done")
    assert [t["id"] for t in json.loads(out.out)] == [task_id]
    assert run("delete", str(task_id))[0] == 0
    assert run("get", str(task_id))[0] == 1

    if service_url.startswith("redis"):
        backend = create_backend(service_url, prefix="cli-it")
        backend.client.delete(*backend.client.keys("cli-it:*") or ["cli-it:none"])
        backend.close()


@pytest.fixture
def pg_factory_or_none(request, service_url):
    """Empty the PostgreSQL table before the CLI test touches it."""
    if service_url.startswith("postgres"):
        request.getfixturevalue("pg_factory")
