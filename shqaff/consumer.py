from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskContext:
    """Read-only facts about the task a consumer is running."""

    id: int
    task_name: str
    #: 1 on the first run, 2 on the first retry, ...
    attempt: int
    max_retries: int


class Consumer(ABC):
    """Processes the tasks enqueued for :attr:`name`.

    ``run`` receives the task's payload. To also get a :class:`TaskContext`
    (id, task_name, attempt, max_retries), declare a ``task`` parameter, or
    ``**kwargs``::

        def run(self, payload: dict, task: TaskContext) -> None: ...

    Consumers whose ``run`` takes only the payload are called as before.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @abstractmethod
    def run(self, payload: dict) -> None:
        pass
