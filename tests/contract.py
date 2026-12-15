"""Behavioural contract every :class:`~shqaff.backends.TaskBackend` must meet.

The class is not collected on its own (no ``Test`` prefix). A concrete test
module subclasses it and provides a ``backend`` fixture that yields a fresh,
empty backend, so the very same assertions run against the in-memory store,
SQLite, fakeredis and, in ``tests/integration``, real PostgreSQL and Redis.
"""

from datetime import datetime, timedelta, timezone

import pytest

from shqaff.backends import TaskBackend, TaskRecord
from shqaff.status import TaskStatus


def _make(faker, **overrides):
    data = {
        "task_name": faker.slug(),
        "consumer": faker.word(),
        "payload": {"email": faker.email(), "n": faker.random_int()},
        "max_retries": faker.random_int(min=1, max=5),
    }
    data.update(overrides)
    return data


class BackendContract:
    """Mix into a ``Test*`` class that defines a ``backend`` fixture."""

    # -- create / get ---------------------------------------------------
    def test_is_a_task_backend(self, backend):
        assert isinstance(backend, TaskBackend)

    def test_create_returns_pending_record_with_defaults(self, backend, faker):
        data = _make(faker)
        task = backend.create(**data)

        assert isinstance(task, TaskRecord)
        assert isinstance(task.id, int)
        assert task.task_name == data["task_name"]
        assert task.consumer == data["consumer"]
        assert task.payload == data["payload"]
        assert task.max_retries == data["max_retries"]
        assert task.retries == 0
        assert task.error is None
        assert task.status == TaskStatus.PENDING.value
        assert isinstance(task.created_at, datetime)

    def test_create_assigns_increasing_ids(self, backend, faker):
        ids = [backend.create(**_make(faker)).id for _ in range(3)]
        assert ids == sorted(ids)
        assert len(set(ids)) == 3

    def test_create_accepts_explicit_status_and_none_payload(self, backend):
        task = backend.create(
            task_name="t", consumer="c", payload=None, status=TaskStatus.DONE
        )
        assert task.payload is None
        assert backend.get(task.id).status == TaskStatus.DONE.value

    def test_get_roundtrips_and_returns_none_for_missing(self, backend, faker):
        data = _make(faker, payload={"nested": {"a": [1, 2, None]}, "ok": True})
        task = backend.create(**data)

        fetched = backend.get(task.id)
        assert fetched.id == task.id
        assert fetched.payload == data["payload"]
        assert backend.get(999_999) is None

    def test_returned_records_are_detached_copies(self, backend, faker):
        task = backend.create(**_make(faker))
        task.status = TaskStatus.DONE.value
        task.payload["mutated"] = True

        fresh = backend.get(task.id)
        assert fresh.status == TaskStatus.PENDING.value
        assert "mutated" not in fresh.payload

    # -- list / count ---------------------------------------------------
    def test_list_and_count_filter_by_status(self, backend, faker):
        for _ in range(3):
            backend.create(**_make(faker))
        done = backend.create(**_make(faker))
        backend.set_status(done.id, TaskStatus.DONE)

        assert backend.count() == 4
        assert backend.count(status=TaskStatus.PENDING) == 3
        assert backend.count(status="done") == 1
        assert backend.count(status=TaskStatus.FAILED) == 0

        pending = backend.list(status=TaskStatus.PENDING)
        assert len(pending) == 3
        assert {t.status for t in pending} == {TaskStatus.PENDING.value}

    def test_list_is_ordered_by_id_and_paginates(self, backend, faker):
        ids = [backend.create(**_make(faker)).id for _ in range(5)]

        assert [t.id for t in backend.list()] == ids
        assert [t.id for t in backend.list(limit=2, offset=1)] == ids[1:3]
        assert [t.id for t in backend.list(offset=3)] == ids[3:]
        assert backend.list(limit=0) == []

    # -- update / save --------------------------------------------------
    def test_update_mutates_whitelisted_fields(self, backend, faker):
        task = backend.create(**_make(faker))

        updated = backend.update(
            task.id, payload={"x": 1}, status=TaskStatus.IN_PROGRESS, retries=2
        )

        assert updated.payload == {"x": 1}
        assert updated.status == TaskStatus.IN_PROGRESS.value
        assert updated.retries == 2
        assert backend.get(task.id).status == TaskStatus.IN_PROGRESS.value
        assert backend.count(status=TaskStatus.PENDING) == 0
        assert backend.count(status=TaskStatus.IN_PROGRESS) == 1

    def test_update_can_clear_nullable_fields(self, backend):
        task = backend.create(task_name="t", consumer="c", payload={"a": 1})
        backend.update(task.id, error="boom")
        cleared = backend.update(task.id, error=None, payload=None)

        assert cleared.error is None
        assert cleared.payload is None
        assert backend.get(task.id).error is None

    def test_update_missing_returns_none(self, backend):
        assert backend.update(424242, status=TaskStatus.DONE) is None

    def test_update_rejects_unknown_or_protected_field(self, backend, faker):
        task = backend.create(**_make(faker))
        with pytest.raises(ValueError):
            backend.update(task.id, id=1)
        with pytest.raises(ValueError):
            backend.update(task.id, created_at=None)
        with pytest.raises(ValueError):
            backend.update(task.id, nonsense="x")

    def test_set_status_accepts_enum_and_str(self, backend, faker):
        task = backend.create(**_make(faker))
        assert backend.set_status(task.id, "done").status == TaskStatus.DONE.value
        assert (
            backend.set_status(task.id, TaskStatus.FAILED).status
            == TaskStatus.FAILED.value
        )

    def test_save_persists_mutations_of_a_record(self, backend, faker):
        task = backend.create(**_make(faker))
        task.error = "boom"
        task.retries = 1
        task.status = TaskStatus.FAILED.value

        saved = backend.save(task)

        fresh = backend.get(task.id)
        assert saved.id == task.id
        assert (fresh.error, fresh.retries, fresh.status) == ("boom", 1, "failed")
        assert backend.count(status=TaskStatus.FAILED) == 1
        assert backend.count(status=TaskStatus.PENDING) == 0

    def test_save_of_deleted_record_returns_none(self, backend, faker):
        task = backend.create(**_make(faker))
        backend.delete(task.id)
        assert backend.save(task) is None

    # -- delete ---------------------------------------------------------
    def test_delete(self, backend, faker):
        task = backend.create(**_make(faker))

        assert backend.delete(task.id) is True
        assert backend.get(task.id) is None
        assert backend.delete(task.id) is False
        assert backend.count() == 0
        assert backend.list(status=TaskStatus.PENDING) == []

    # -- claim ----------------------------------------------------------
    def test_claim_marks_tasks_in_progress_atomically(self, backend, faker):
        ids = [backend.create(**_make(faker, consumer="w")).id for _ in range(3)]

        claimed = backend.claim_pending(2)

        assert [t.id for t in claimed] == ids[:2]
        assert all(t.status == TaskStatus.IN_PROGRESS.value for t in claimed)
        assert all(t.last_attempt_at is not None for t in claimed)
        assert backend.get(ids[0]).status == TaskStatus.IN_PROGRESS.value
        assert backend.count(status=TaskStatus.PENDING) == 1

    def test_claim_never_returns_a_task_twice(self, backend, faker):
        for _ in range(5):
            backend.create(**_make(faker))

        first = {t.id for t in backend.claim_pending(3)}
        second = {t.id for t in backend.claim_pending(3)}

        assert len(first) == 3 and len(second) == 2
        assert first.isdisjoint(second)
        assert backend.claim_pending(3) == []

    def test_claim_is_fifo_even_after_a_task_was_touched(self, backend, faker):
        ids = [backend.create(**_make(faker)).id for _ in range(3)]
        backend.update(ids[0], error="x")
        backend.update(ids[0], error=None)

        assert [t.id for t in backend.claim_pending(3)] == ids

    def test_claim_skips_non_pending(self, backend, faker):
        done = backend.create(**_make(faker))
        backend.set_status(done.id, TaskStatus.DONE)
        pending = backend.create(**_make(faker))

        assert [t.id for t in backend.claim_pending(10)] == [pending.id]

    def test_claim_filters_by_consumer(self, backend, faker):
        a = backend.create(**_make(faker, consumer="a"))
        b = backend.create(**_make(faker, consumer="b"))
        c = backend.create(**_make(faker, consumer="c"))

        claimed = backend.claim_pending(10, consumers=["a", "c"])

        assert [t.id for t in claimed] == [a.id, c.id]
        assert backend.get(b.id).status == TaskStatus.PENDING.value
        assert backend.claim_pending(10, consumers=[]) == []

    def test_claim_with_non_positive_batch_returns_nothing(self, backend, faker):
        backend.create(**_make(faker))
        assert backend.claim_pending(0) == []
        assert backend.count(status=TaskStatus.PENDING) == 1

    def test_requeue_after_claim_makes_task_claimable_again(self, backend, faker):
        task = backend.create(**_make(faker))
        (claimed,) = backend.claim_pending(1)
        claimed.status = TaskStatus.PENDING.value
        claimed.retries += 1
        backend.save(claimed)

        (again,) = backend.claim_pending(1)
        assert again.id == task.id
        assert again.retries == 1

    # -- delayed retries (#19) -------------------------------------------
    def test_next_attempt_at_roundtrips_as_aware_utc(self, backend):
        task = backend.create(task_name="t", consumer="c")
        assert task.next_attempt_at is None

        when = datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        backend.update(task.id, next_attempt_at=when)
        assert backend.get(task.id).next_attempt_at == when

        backend.update(task.id, next_attempt_at=None)
        assert backend.get(task.id).next_attempt_at is None

    def test_claim_skips_tasks_whose_retry_is_not_due(self, backend):
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        later = backend.create(task_name="later", consumer="c")
        backend.update(later.id, next_attempt_at=future)
        due = backend.create(task_name="due", consumer="c")
        backend.update(due.id, next_attempt_at=past)
        fresh = backend.create(task_name="fresh", consumer="c")

        assert [t.id for t in backend.claim_pending(10)] == [due.id, fresh.id]
        assert backend.get(later.id).status == TaskStatus.PENDING.value

    def test_delayed_task_is_claimed_once_due(self, backend):
        task = backend.create(task_name="t", consumer="c")
        backend.update(task.id, next_attempt_at=datetime.now(timezone.utc) + timedelta(hours=1))
        assert backend.claim_pending(10) == []

        backend.update(task.id, next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        assert [t.id for t in backend.claim_pending(10)] == [task.id]

    def test_delayed_tasks_still_count_and_list_as_pending(self, backend):
        task = backend.create(task_name="t", consumer="c")
        backend.update(task.id, next_attempt_at=datetime.now(timezone.utc) + timedelta(hours=1))

        assert backend.count(status=TaskStatus.PENDING) == 1
        assert [t.id for t in backend.list(status=TaskStatus.PENDING)] == [task.id]

    def test_due_tasks_are_claimed_in_id_order(self, backend):
        ids = [backend.create(task_name=f"t{i}", consumer="c").id for i in range(3)]
        past = datetime.now(timezone.utc) - timedelta(seconds=5)
        backend.update(ids[0], next_attempt_at=past)

        assert [t.id for t in backend.claim_pending(3)] == ids

    def test_status_change_of_a_delayed_task_is_respected(self, backend):
        task = backend.create(task_name="t", consumer="c")
        backend.update(task.id, next_attempt_at=datetime.now(timezone.utc) + timedelta(hours=1))
        backend.set_status(task.id, TaskStatus.DONE)
        assert backend.claim_pending(10) == []

        backend.update(task.id, status=TaskStatus.PENDING, next_attempt_at=None)
        assert [t.id for t in backend.claim_pending(10)] == [task.id]

    def test_deleting_a_delayed_task_removes_it_from_claims(self, backend):
        task = backend.create(task_name="t", consumer="c")
        backend.update(task.id, next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        backend.delete(task.id)
        assert backend.claim_pending(10) == []

    def test_save_persists_next_attempt_at(self, backend):
        task = backend.create(task_name="t", consumer="c")
        (claimed,) = backend.claim_pending(1)
        claimed.status = TaskStatus.PENDING.value
        claimed.next_attempt_at = datetime.now(timezone.utc) + timedelta(hours=1)
        backend.save(claimed)

        assert backend.claim_pending(1) == []
        assert backend.get(task.id).next_attempt_at == claimed.next_attempt_at
