"""Redis schedules, under the task backend's key prefix ``<p>``:

* ``<p>:schedule:<name>``  -- hash with the schedule's fields
* ``<p>:schedules``        -- sorted set of every name (score 0: by name)
* ``<p>:schedules:due``    -- enabled names, score = ``next_run_at`` (epoch)

A due run is enqueued by one Lua script that checks ``next_run_at`` is still
the value the scheduler read (compare-and-set), creates the task exactly as
:meth:`RedisBackend.create` would, and advances the schedule, so concurrent
schedulers enqueue each run once.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from shqaff.backends.base import TaskRecord
from shqaff.backends.redis import RedisBackend, _text
from shqaff.scheduler.base import Schedule, Scheduler, next_run_after
from shqaff.status import TaskStatus

# KEYS[1] = schedule hash, KEYS[2] = schedules:due, KEYS[3] = seq,
# KEYS[4] = ids, KEYS[5] = status:pending, KEYS[6] = ready
# ARGV[1] = next_run_at the caller read, ARGV[2] = new next_run_at (ISO),
# ARGV[3] = new next_run_at (epoch), ARGV[4] = now (ISO), ARGV[5] = task key
# prefix, ARGV[6] = schedule name, ARGV[7] = pending status
_ENQUEUE_SCRIPT = """
local s = KEYS[1]
if redis.call('HGET', s, 'enabled') ~= '1' then return false end
if redis.call('HGET', s, 'next_run_at') ~= ARGV[1] then return false end
local f = redis.call('HMGET', s, 'task_name', 'consumer', 'payload', 'max_retries')
local id = redis.call('INCR', KEYS[3])
local key = ARGV[5] .. id
redis.call('HSET', key, 'task_name', f[1], 'consumer', f[2], 'status', ARGV[7],
  'retries', '0', 'max_retries', f[4], 'created_at', ARGV[4])
if f[3] then redis.call('HSET', key, 'payload', f[3]) end
redis.call('ZADD', KEYS[4], id, id)
redis.call('ZADD', KEYS[5], id, id)
redis.call('ZADD', KEYS[6], id, id)
redis.call('HSET', s, 'next_run_at', ARGV[2], 'last_enqueued_at', ARGV[4])
redis.call('ZADD', KEYS[2], ARGV[3], ARGV[6])
return id
"""


def _decode(name: str, raw: Dict[Any, Any]) -> Schedule:
    data = {_text(k): _text(v) for k, v in raw.items()}
    last = data.get("last_enqueued_at")
    return Schedule(
        name=name,
        task_name=data["task_name"],
        consumer=data["consumer"],
        interval=float(data["interval"]),
        next_run_at=datetime.fromisoformat(data["next_run_at"]),
        payload=json.loads(data["payload"]) if "payload" in data else None,
        max_retries=int(data["max_retries"]),
        enabled=data.get("enabled") == "1",
        last_enqueued_at=datetime.fromisoformat(last) if last else None,
    )


class RedisScheduler(Scheduler):
    """Schedules stored in Redis next to the tasks; see the module docstring."""

    backend: RedisBackend

    def __init__(self, backend: RedisBackend):
        super().__init__(backend)
        self.client = backend.client
        self.prefix = backend.prefix
        self._enqueue = self.client.register_script(_ENQUEUE_SCRIPT)

    # -- keys -----------------------------------------------------------
    def _key(self, name: str) -> str:
        return f"{self.prefix}:schedule:{name}"

    @property
    def _names_key(self) -> str:
        return f"{self.prefix}:schedules"

    @property
    def _due_key(self) -> str:
        return f"{self.prefix}:schedules:due"

    def _file(self, pipe: Any, sched: Schedule) -> None:
        """Queue commands that store ``sched`` and its index entries."""
        mapping = {
            "task_name": sched.task_name,
            "consumer": sched.consumer,
            "interval": repr(sched.interval),
            "next_run_at": sched.next_run_at.isoformat(),
            "max_retries": str(sched.max_retries),
            "enabled": "1" if sched.enabled else "0",
        }
        key = self._key(sched.name)
        if sched.payload is not None:
            mapping["payload"] = json.dumps(sched.payload)
        else:
            pipe.hdel(key, "payload")
        if sched.last_enqueued_at is not None:
            mapping["last_enqueued_at"] = sched.last_enqueued_at.isoformat()
        pipe.hset(key, mapping=mapping)
        pipe.zadd(self._names_key, {sched.name: 0})
        if sched.enabled:
            pipe.zadd(self._due_key, {sched.name: sched.next_run_at.timestamp()})
        else:
            pipe.zrem(self._due_key, sched.name)

    def _change(self, name: str, edit: Any) -> Optional[Schedule]:
        """Read ``name``, let ``edit`` change it, write it back atomically."""
        key = self._key(name)
        result: List[Optional[Schedule]] = [None]

        def tx(pipe: Any) -> None:
            raw = pipe.hgetall(key)
            sched = edit(_decode(name, raw) if raw else None)
            result[0] = sched
            if sched is None:
                return
            pipe.multi()
            self._file(pipe, sched)

        self.client.transaction(tx, key)
        return result[0].copy() if result[0] else None

    # -- definitions ----------------------------------------------------
    def _upsert(
        self,
        name: str,
        definition: Dict[str, Any],
        start_at: Optional[datetime],
        enabled: Optional[bool],
        now: datetime,
    ) -> Schedule:
        def edit(old: Optional[Schedule]) -> Schedule:
            if old is None:
                return Schedule(
                    name=name,
                    next_run_at=start_at or now,
                    enabled=True if enabled is None else enabled,
                    **definition,
                )
            for key, value in definition.items():
                setattr(old, key, value)
            if start_at is not None:
                old.next_run_at = start_at
            if enabled is not None:
                old.enabled = enabled
            return old

        sched = self._change(name, edit)
        assert sched is not None
        return sched

    def get(self, name: str) -> Optional[Schedule]:
        raw = self.client.hgetall(self._key(name))
        return _decode(name, raw) if raw else None

    def list(self) -> List[Schedule]:
        names = [_text(n) for n in self.client.zrange(self._names_key, 0, -1)]
        found = [self.get(name) for name in names]
        return [s for s in found if s is not None]

    def delete(self, name: str) -> bool:
        pipe = self.client.pipeline(transaction=True)
        pipe.delete(self._key(name))
        pipe.zrem(self._names_key, name)
        pipe.zrem(self._due_key, name)
        removed = pipe.execute()[0]
        return bool(removed)

    def _set_enabled(self, name: str, enabled: bool) -> Optional[Schedule]:
        def edit(old: Optional[Schedule]) -> Optional[Schedule]:
            if old is not None:
                old.enabled = enabled
            return old

        return self._change(name, edit)

    # -- enqueueing -----------------------------------------------------
    def _enqueue_due(self, now: datetime) -> List[TaskRecord]:
        names = self.client.zrangebyscore(self._due_key, "-inf", repr(now.timestamp()))
        backend = self.backend
        created: List[TaskRecord] = []
        for name in sorted(_text(n) for n in names):
            seen = self.client.hget(self._key(name), "next_run_at")
            if seen is None:
                self.client.zrem(self._due_key, name)  # deleted meanwhile
                continue
            sched = self.get(name)
            if sched is None or not sched.enabled or sched.next_run_at > now:
                continue
            upcoming = next_run_after(sched.next_run_at, sched.interval, now)
            task_id = self._enqueue(
                keys=[
                    self._key(name),
                    self._due_key,
                    f"{backend.prefix}:seq",
                    backend._ids_key,
                    backend._status_key(TaskStatus.PENDING.value),
                    backend._ready_key,
                ],
                args=[
                    _text(seen),
                    upcoming.isoformat(),
                    repr(upcoming.timestamp()),
                    now.isoformat(),
                    f"{backend.prefix}:task:",
                    name,
                    TaskStatus.PENDING.value,
                ],
            )
            if task_id is None:  # another scheduler took this run
                continue
            task = backend.get(int(task_id))
            if task is not None:
                created.append(task)
        return created
