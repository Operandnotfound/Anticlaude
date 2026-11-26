"""The aider engine: the original Anticlaude backend, kept as an option.

aider-chat brings a repo map, better edit formats and a large dependency
tree. It is the right choice when the machine can afford it; the lean
engine exists precisely for when it can't.
"""
from __future__ import annotations

import logging
import os
import subprocess

from anticlaude.context import read_conventions, read_recent_memory
from anticlaude.engines.base import BaseEngine, EngineError
from anticlaude.shell import resolve_executable
from anticlaude.tasksdef import Task

logger = logging.getLogger("anticlaude")


def resolve_aider() -> str | None:
    return resolve_executable("aider")


class AiderEngine(BaseEngine):
    name = "aider"

    def prepare(self) -> None:
        if resolve_aider() is None:
            raise EngineError(
                "aider is not installed. Either `pip install aider-chat` or use the "
                "built-in lean engine instead (--engine lean), which has no extra "
                "dependencies."
            )

    def _build_prompt(self, task: Task, failure: str | None) -> str:
        cfg = self.cfg
        conventions = read_conventions(cfg.root)
        memory = read_recent_memory(cfg.workspace_abs)

        parts = [
            "You are the coding worker inside an autonomous local software engineering system.",
            "Your job is to implement ONLY the current task below. Do not make unrelated changes.",
            "Inspect the repository before editing. Reuse existing code and conventions.",
            "Do not claim the task is complete until the implementation is actually finished.",
            "",
            "PROJECT CONVENTIONS:",
            conventions or "(none)",
        ]
        if memory:
            parts += ["", "RECENT PROJECT MEMORY (what was done just before this task):", memory]

        parts += [
            "",
            f"TASK ID: {task.id}",
            f"TASK: {task.name}",
            "",
            "DESCRIPTION:",
            task.description or "(no additional description)",
        ]

        if failure:
            parts += [
                "",
                "THE PREVIOUS ATTEMPT FAILED. Investigate the actual failure below rather than",
                "blindly rewriting code from scratch.",
                "",
                "VERIFICATION / ERROR OUTPUT:",
                failure[-cfg.failure_tail_chars:],
            ]

        parts += [
            "",
            "WORKFLOW: inspect relevant files -> implement the change -> run verification ->",
            "fix problems found -> leave unrelated files alone.",
        ]
        return "\n".join(parts)

    def attempt(self, task: Task, failure: str | None, attempt_no: int) -> tuple[bool, str]:
        cfg = self.cfg
        aider_path = resolve_aider()
        if aider_path is None:  # vanished mid-run
            return False, "aider executable disappeared from PATH."

        prompt = self._build_prompt(task, failure)
        self.last_prompt = prompt

        command = [
            aider_path,
            "--model", f"ollama/{cfg.model}",
            "--edit-format", cfg.edit_format,
            "--yes-always",
            "--no-auto-commits",   # the runner owns git commits, nobody else
            "--no-show-model-warnings",
            "--no-pretty",
            "--message", prompt,
        ]

        env = os.environ.copy()
        env["OLLAMA_API_BASE"] = cfg.ollama_url

        logger.info("Starting Aider with model ollama/%s (edit-format=%s)", cfg.model, cfg.edit_format)
        try:
            process = subprocess.run(
                command, cwd=str(cfg.workspace_abs), capture_output=True,
                timeout=cfg.attempt_timeout_seconds, encoding="utf-8",
                errors="replace", env=env,
            )
        except FileNotFoundError:
            return False, "Aider executable could not be run even though it was resolved on PATH."
        except subprocess.TimeoutExpired:
            return False, f"Aider exceeded the {cfg.attempt_timeout_seconds}s attempt timeout."
        except OSError as exc:
            return False, f"Could not start Aider: {exc}"

        output = "\n".join(p for p in (process.stdout.strip(), process.stderr.strip()) if p)
        self.last_response = output
        if process.returncode != 0:
            logger.error("Aider exited with code %s.", process.returncode)
            return False, output or (
                "(Aider produced no output — check that Ollama is running and the model is pulled.)"
            )
        logger.info("Aider finished.")
        return True, output
