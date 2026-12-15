import os
from dataclasses import asdict, dataclass

from shqaff.backends import create_backend
from shqaff.config import DATABASE_URL
from shqaff.event_loop import process_tasks
from shqaff.registry import register_consumer
from shqaff.consumer import Consumer
from shqaff.producer import create_task


@dataclass
class DemoPayload:
    message: str
    number: int


class DemoConsumer(Consumer):

    @property
    def name(self) -> str:
        return "demo_task"

    def run(self, payload: dict) -> None:
        data = DemoPayload(**payload)
        print("DemoConsumer received:", data)


if __name__ == "__main__":
    # Any backend URL: postgresql+psycopg2://..., redis://..., sqlite://...
    backend = create_backend(os.getenv("SHQAFF_DATABASE_URL") or DATABASE_URL)
    register_consumer(DemoConsumer)
    create_task(
        backend,
        task_name="demo",
        consumer="demo_task",
        payload=asdict(DemoPayload("hello", 1)),
    )
    process_tasks(db=backend, poll_interval=2)
