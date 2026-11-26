from __future__ import annotations

from abc import ABC, abstractmethod

from anticlaude.tasksdef import Task


class EngineError(RuntimeError):
    """Raised when an engine cannot even start (missing binary, missing script)."""


class BaseEngine(ABC):
    """An engine turns (task, previous failure) into file changes on disk.

    One call to `attempt` is one *attempt* of the task loop: the runner
    stays responsible for verification, retrying, git commits and memory —
    the source of truth is always the verify commands, never the model's
    own confidence."""

    name = "base"

    def __init__(self, cfg):
        self.cfg = cfg
        self.last_prompt: str | None = None
        self.last_response: str | None = None

    @abstractmethod
    def attempt(self, task: Task, failure: str | None, attempt_no: int) -> tuple[bool, str]:
        """Run one attempt. Returns (ok, transcript-for-memory-and-logs)."""

    def prepare(self) -> None:
        """Fail fast before the loop starts if the engine cannot run."""
