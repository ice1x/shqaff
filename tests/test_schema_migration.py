"""Tables created by shqaff 0.0.3 gain the next_attempt_at column on init (#19)."""

from sqlalchemy import create_engine, inspect, text

from shqaff.backends import SQLAlchemyBackend, create_backend
from shqaff.schema import ensure_schema

OLD_TABLE = """
CREATE TABLE task_queue (
    id INTEGER PRIMARY KEY,
    task_name VARCHAR NOT NULL,
    payload JSON,
    consumer VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    retries INTEGER NOT NULL,
    max_retries INTEGER NOT NULL,
    error TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME,
    last_attempt_at DATETIME
)
"""


def _old_db(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.sqlite'}"
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text(OLD_TABLE))
        conn.execute(
            text(
                "INSERT INTO task_queue (task_name, payload, consumer, status, retries,"
                " max_retries) VALUES ('old', '{\"a\": 1}', 'c', 'pending', 0, 3)"
            )
        )
    return url, engine


def _columns(engine):
    return {c["name"] for c in inspect(engine).get_columns("task_queue")}


def test_ensure_schema_adds_the_missing_column(tmp_path):
    _, engine = _old_db(tmp_path)
    assert "next_attempt_at" not in _columns(engine)

    ensure_schema(engine)
    ensure_schema(engine)  # idempotent

    assert "next_attempt_at" in _columns(engine)


def test_backend_init_upgrades_and_old_rows_stay_claimable(tmp_path):
    url, _ = _old_db(tmp_path)

    backend = create_backend(url)  # init=True runs the upgrade
    try:
        assert isinstance(backend, SQLAlchemyBackend)
        (task,) = backend.claim_pending(10)
        assert (task.task_name, task.payload, task.next_attempt_at) == ("old", {"a": 1}, None)
    finally:
        backend.close()


def test_ensure_schema_creates_a_fresh_table(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'new.sqlite'}")
    ensure_schema(engine)
    assert "next_attempt_at" in _columns(engine)
