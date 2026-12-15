"""The shared backend contract, against real PostgreSQL and Redis."""

from tests.contract import BackendContract


class TestRealBackends(BackendContract):
    """``backend`` comes from tests/integration/conftest.py, parametrised."""


def test_postgres_init_adds_the_column_to_an_old_table(pg_factory, pg_engine):
    """A table from shqaff 0.0.3 has no next_attempt_at; init adds it (#19)."""
    from sqlalchemy import inspect, text

    with pg_engine.begin() as conn:
        conn.execute(text("ALTER TABLE task_queue DROP COLUMN next_attempt_at"))
    assert "next_attempt_at" not in {
        c["name"] for c in inspect(pg_engine).get_columns("task_queue")
    }

    pg_factory().init()

    assert "next_attempt_at" in {
        c["name"] for c in inspect(pg_engine).get_columns("task_queue")
    }
