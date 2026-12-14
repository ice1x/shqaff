from dataclasses import dataclass, field
from typing import Any

from shqaff.fsm import TaskStateMachine


@dataclass
class Task:
    """Drives a task's status through the FSM.

    ``task`` is anything with a ``status`` attribute: a backend-neutral
    :class:`~shqaff.backends.TaskRecord` or a :class:`~shqaff.models.TaskQueue`
    row.
    """

    task: Any
    fsm: TaskStateMachine = field(init=False)

    def __post_init__(self):
        self.fsm = TaskStateMachine(initial=self.task.status)

    def start(self):
        self.fsm.start()
        self.task.status = self.fsm.get_state().value

    def succeed(self):
        self.fsm.succeed()
        self.task.status = self.fsm.get_state().value

    def fail(self):
        self.fsm.fail()
        self.task.status = self.fsm.get_state().value

    @property
    def model(self) -> Any:
        return self.task
