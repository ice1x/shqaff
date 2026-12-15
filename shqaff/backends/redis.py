"""Redis backend.

Key layout (``<p>`` is the backend's ``prefix``):

* ``<p>:seq``              -- INCR counter that hands out task ids
* ``<p>:task:<id>``        -- hash with the task's fields
* ``<p>:ids``              -- sorted set of every id (score = id)
* ``<p>:status:<status>``  -- sorted set of ids per status (score = id)
* ``<p>:ready``            -- pending ids that may run now (score = id)
* ``<p>:delayed``          -- pending ids waiting for a retry
                             (score = ``next_attempt_at`` as epoch seconds)

Sorted sets scored by id give FIFO order, cheap ``count`` (ZCARD) and paging
(ZRANGE). Every pending task is in ``status:pending`` and in exactly one of
``ready`` and ``delayed``. Claiming runs as one Lua script, so it is atomic
across any number of workers: it first moves due ids from ``delayed`` to
``ready``, then takes the oldest ready ids. The script touches keys it
builds from the prefix, which Redis Cluster does not allow across slots: use a
single Redis node (or a primary with replicas) for a queue.

The ``redis`` package is an optional dependency: ``pip install shqaff[redis]``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

from shqaff.backends.base import StatusLike, TaskBackend, TaskRecord, status_value
from shqaff.status import TaskStatus

if TYPE_CHECKING:  # pragma: no cover
    from redis import Redis

_INT_FIELDS = ("retries", "max_retries")
_DATETIME_FIELDS = ("created_at", "updated_at", "last_attempt_at", "next_attempt_at")

# KEYS[1] = ready, KEYS[2] = delayed, KEYS[3] = status:pending,
# KEYS[4] = status:in_progress
# ARGV[1] = batch size, ARGV[2] = ISO timestamp, ARGV[3] = task key prefix,
# ARGV[4] = now as epoch seconds, ARGV[5] = "1" to filter by consumer,
# ARGV[6..] = allowed consumers
_CLAIM_SCRIPT = """
local batch = tonumber(ARGV[1])
local now = ARGV[2]
local task_prefix = ARGV[3]
local due = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', ARGV[4])
for _, id in ipairs(due) do
  redis.call('ZREM', KEYS[2], id)
  redis.call('ZADD', KEYS[1], tonumber(id), id)
end
local allowed = nil
if ARGV[5] == '1' then
  allowed = {}
  for i = 6, #ARGV do allowed[ARGV[i]] = true end
end
local claimed = {}
local start = 0
local chunk = 200
while #claimed < batch do
  local ids = redis.call('ZRANGE', KEYS[1], start, start + chunk - 1)
  if #ids == 0 then break end
  for _, id in ipairs(ids) do
    local ok = true
    if allowed then
      local consumer = redis.call('HGET', task_prefix .. id, 'consumer')
      ok = consumer and allowed[consumer]
    end
    if ok then
      claimed[#claimed + 1] = id
      if #claimed >= batch then break end
    end
  end
  start = start + chunk
end
for _, id in ipairs(claimed) do
  redis.call('ZREM', KEYS[1], id)
  redis.call('ZREM', KEYS[3], id)
  redis.call('ZADD', KEYS[4], tonumber(id), id)
  redis.call('HSET', task_prefix .. id,
    'status', 'in_progress', 'last_attempt_at', now, 'updated_at', now)
end
return claimed
"""


def _text(value: Any) -> Any:
    return value.decode() if isinstance(value, bytes) else value


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _encode(fields: Dict[str, Any]) -> Tuple[Dict[str, str], List[str]]:
    """Split fields into a hash mapping and a list of fields to delete (None)."""
    mapping: Dict[str, str] = {}
    removed: List[str] = []
    for key, value in fields.items():
        if value is None:
            removed.append(key)
        elif key == "payload":
            mapping[key] = json.dumps(value)
        elif isinstance(value, datetime):
            mapping[key] = value.isoformat()
        else:
            mapping[key] = str(value)
    return mapping, removed


def _decode(task_id: int, raw: Dict[Any, Any]) -> TaskRecord:
    data = {_text(k): _text(v) for k, v in raw.items()}
    kwargs: Dict[str, Any] = {
        "id": task_id,
        "task_name": data["task_name"],
        "consumer": data["consumer"],
        "status": data.get("status", TaskStatus.PENDING.value),
        "error": data.get("error"),
    }
    if "payload" in data:
        kwargs["payload"] = json.loads(data["payload"])
    for key in _INT_FIELDS:
        if key in data:
            kwargs[key] = int(data[key])
    for key in _DATETIME_FIELDS:
        if key in data:
            kwargs[key] = datetime.fromisoformat(data[key])
    return TaskRecord(**kwargs)


class RedisBackend(TaskBackend):
    """Stores tasks in Redis under ``prefix``; see the module docstring."""

    def __init__(self, client: "Redis", *, prefix: str = "shqaff"):
        self.client = client
        self.prefix = prefix
        self._claim = client.register_script(_CLAIM_SCRIPT)

    @classmethod
    def from_url(
        cls, url: str, *, prefix: str = "shqaff", **client_kwargs: Any
    ) -> "RedisBackend":
        try:
            import redis
        except ImportError as exc:  # pragma: no cover - depends on install
            raise ImportError(
                "The Redis backend needs the 'redis' package: "
                "pip install 'shqaff[redis]'"
            ) from exc
        client_kwargs.setdefault("decode_responses", True)
        return cls(redis.Redis.from_url(url, **client_kwargs), prefix=prefix)

    # -- keys -----------------------------------------------------------
    def _task_key(self, task_id: int) -> str:
        return f"{self.prefix}:task:{task_id}"

    def _status_key(self, status: str) -> str:
        return f"{self.prefix}:status:{status}"

    @property
    def _ids_key(self) -> str:
        return f"{self.prefix}:ids"

    @property
    def _ready_key(self) -> str:
        return f"{self.prefix}:ready"

    @property
    def _delayed_key(self) -> str:
        return f"{self.prefix}:delayed"

    def _index(
        self,
        pipe: Any,
        task_id: int,
        old_status: Optional[str],
        status: str,
        next_attempt_at: Optional[datetime],
    ) -> None:
        """Queue commands that file ``task_id`` under its status and readiness."""
        member = str(task_id)
        if old_status is not None and old_status != status:
            pipe.zrem(self._status_key(old_status), member)
        pipe.zadd(self._status_key(status), {member: task_id})
        pipe.zrem(self._ready_key, member)
        pipe.zrem(self._delayed_key, member)
        if status != TaskStatus.PENDING.value:
            return
        if next_attempt_at is not None and next_attempt_at > _now():
            pipe.zadd(self._delayed_key, {member: next_attempt_at.timestamp()})
        else:
            pipe.zadd(self._ready_key, {member: task_id})

    # -- lifecycle ------------------------------------------------------
    def init(self) -> None:
        self.client.ping()

    def close(self) -> None:
        self.client.close()

    # -- create / read --------------------------------------------------
    def create(
        self,
        *,
        task_name: str,
        consumer: str,
        payload: Optional[dict] = None,
        max_retries: int = 3,
        status: StatusLike = TaskStatus.PENDING,
    ) -> TaskRecord:
        task_id = int(self.client.incr(f"{self.prefix}:seq"))
        record = TaskRecord(
            id=task_id,
            task_name=task_name,
            consumer=consumer,
            payload=payload,
            status=status_value(status),
            max_retries=max_retries,
            created_at=_now(),
        )
        fields = record.to_dict()
        del fields["id"]
        mapping, _ = _encode(fields)

        pipe = self.client.pipeline(transaction=True)
        pipe.hset(self._task_key(task_id), mapping=mapping)  # type: ignore[arg-type]
        pipe.zadd(self._ids_key, {str(task_id): task_id})
        self._index(pipe, task_id, None, record.status, None)
        pipe.execute()
        return record.copy()

    def get(self, task_id: int) -> Optional[TaskRecord]:
        raw = self.client.hgetall(self._task_key(task_id))
        return _decode(task_id, raw) if raw else None

    def _load(self, ids: List[Any]) -> List[TaskRecord]:
        if not ids:
            return []
        pipe = self.client.pipeline(transaction=False)
        for task_id in ids:
            pipe.hgetall(self._task_key(int(_text(task_id))))
        records = []
        for task_id, raw in zip(ids, pipe.execute()):
            if raw:  # deleted between ZRANGE and HGETALL
                records.append(_decode(int(_text(task_id)), raw))
        return records

    def list(
        self,
        *,
        status: Optional[StatusLike] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[TaskRecord]:
        if limit is not None and limit <= 0:
            return []
        key = self._status_key(status_value(status)) if status else self._ids_key
        end = -1 if limit is None else offset + limit - 1
        return self._load(self.client.zrange(key, offset, end))

    def count(self, *, status: Optional[StatusLike] = None) -> int:
        key = self._status_key(status_value(status)) if status else self._ids_key
        return int(self.client.zcard(key))

    # -- update / delete ------------------------------------------------
    def _write(self, task_id: int, fields: Dict[str, Any]) -> Optional[TaskRecord]:
        key = self._task_key(task_id)
        mapping, removed = _encode(fields)
        found = [False]

        def tx(pipe: Any) -> None:
            if not pipe.exists(key):
                return
            found[0] = True
            old_status, old_next = (_text(v) for v in pipe.hmget(key, "status", "next_attempt_at"))
            status = fields.get("status") or old_status
            if "next_attempt_at" in fields:
                next_attempt_at = fields["next_attempt_at"]
            else:
                next_attempt_at = datetime.fromisoformat(old_next) if old_next else None
            pipe.multi()
            if mapping:
                pipe.hset(key, mapping=mapping)
            if removed:
                pipe.hdel(key, *removed)
            self._index(pipe, task_id, old_status, status, next_attempt_at)

        self.client.transaction(tx, key)
        return self.get(task_id) if found[0] else None

    def delete(self, task_id: int) -> bool:
        key = self._task_key(task_id)
        found = [False]

        def tx(pipe: Any) -> None:
            if not pipe.exists(key):
                return
            found[0] = True
            status = _text(pipe.hget(key, "status"))
            pipe.multi()
            pipe.delete(key)
            indexes = (self._ids_key, self._status_key(status), self._ready_key, self._delayed_key)
            for index in indexes:
                pipe.zrem(index, task_id)

        self.client.transaction(tx, key)
        return found[0]

    # -- worker API -----------------------------------------------------
    def claim_pending(
        self, batch_size: int = 10, *, consumers: Optional[Iterable[str]] = None
    ) -> List[TaskRecord]:
        allowed = list(consumers) if consumers is not None else None
        if batch_size <= 0 or allowed == []:
            return []
        now = _now()
        args: List[Any] = [
            batch_size,
            now.isoformat(),
            f"{self.prefix}:task:",
            repr(now.timestamp()),
            "1" if allowed is not None else "0",
            *(allowed or []),
        ]
        ids = self._claim(
            keys=[
                self._ready_key,
                self._delayed_key,
                self._status_key(TaskStatus.PENDING.value),
                self._status_key(TaskStatus.IN_PROGRESS.value),
            ],
            args=args,
        )
        return self._load(list(ids))
