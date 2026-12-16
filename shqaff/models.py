from sqlalchemy import Boolean, Column, DateTime, Float, Integer, JSON, String, Text, func

from sqlalchemy.orm import declarative_base


Base = declarative_base()


class TaskQueue(Base):
    __tablename__ = "task_queue"

    id = Column(Integer, primary_key=True)
    task_name = Column(String, nullable=False)
    payload = Column(JSON, nullable=True)
    consumer = Column(String, nullable=False)
    status = Column(String, default="pending", nullable=False)
    retries = Column(Integer, default=0, nullable=False)
    max_retries = Column(Integer, default=3, nullable=False)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, onupdate=func.now())
    last_attempt_at = Column(DateTime)
    # When a failed task may run again (naive UTC); NULL = as soon as possible.
    next_attempt_at = Column(DateTime, nullable=True)


class ScheduleRow(Base):
    """A periodic schedule (shqaff.scheduler): enqueue a task every interval."""

    __tablename__ = "task_schedule"

    name = Column(String, primary_key=True)
    task_name = Column(String, nullable=False)
    consumer = Column(String, nullable=False)
    payload = Column(JSON, nullable=True)
    max_retries = Column(Integer, default=3, nullable=False)
    interval_seconds = Column(Float, nullable=False)
    # Next time the schedule is due (naive UTC).
    next_run_at = Column(DateTime, nullable=False, index=True)
    enabled = Column(Boolean, default=True, nullable=False)
    last_enqueued_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, onupdate=func.now())
