"""The mock engine: a scripted "model" for offline demos and self-tests.

It lets anyone run Anticlaude's entire pipeline — planning, file edits,
verification, retries, commits, memory — with zero model, zero network and
zero GPU, which is exactly how the project is validated on very weak
hardware (and in CI). Canned replies live in a directory:

    mock/1.txt       response for task "1", attempt 1
    mock/2.2.txt     response for task "2", attempt 2 (after a failure)
    mock/default.txt optional fallback when a task has no script

Responses are parsed with the same file-block parser the lean engine uses,
so the mock exercises the real pipeline, not a fake shortcut.
"""
from __future__ import annotations

import logging

from anticlaude.engines.base import BaseEngine, EngineError
from anticlaude.fileblocks import apply_file_blocks, parse_file_blocks
from anticlaude.tasksdef import Task

logger = logging.getLogger("anticlaude")


def default_mock_dir(cfg):
    """<config file's directory>/mock unless configured explicitly."""
    if cfg.mock_script_dir is not None:
        return cfg.mock_script_dir
    if cfg.config_path is not None:
        return cfg.config_path.parent / "mock"
    return cfg.root / "mock"


class MockEngine(BaseEngine):
    name = "mock"

    def __init__(self, cfg):
        super().__init__(cfg)
        self.script_dir = default_mock_dir(cfg)

    def prepare(self) -> None:
        if not self.script_dir.is_dir():
            raise EngineError(
                f"Mock script directory not found: {self.script_dir}\n"
                "Set mock_script_dir in config.yaml or create a mock/ directory "
                "next to your config file."
            )

    def _response_path(self, task_id: str, attempt_no: int):
        if attempt_no > 1:
            candidate = self.script_dir / f"{task_id}.{attempt_no}.txt"
            if candidate.exists():
                return candidate
            numbered = self.script_dir / f"{task_id}_{attempt_no}.txt"
            if numbered.exists():
                return numbered
        single = self.script_dir / f"{task_id}.txt"
        if single.exists():
            return single
        fallback = self.script_dir / "default.txt"
        return fallback if fallback.exists() else None

    def attempt(self, task: Task, failure: str | None, attempt_no: int) -> tuple[bool, str]:
        path = self._response_path(task.id, attempt_no)
        if path is None:
            return False, (
                f"No mock response for task {task.id} (attempt {attempt_no}) in "
                f"{self.script_dir}. Add {task.id}.txt or default.txt."
            )

        content = path.read_text(encoding="utf-8", errors="replace")
        self.last_prompt = f"[mock script: {path.name}]"
        self.last_response = content

        blocks = parse_file_blocks(content)
        if not blocks:
            return True, (
                f"Mock response {path.name} contained no file blocks — treating as "
                "'no changes needed'."
            )

        written, skipped = apply_file_blocks(self.cfg.workspace_abs, blocks)
        lines = [f"Wrote {len(written)} file(s): {', '.join(written) or '(none)'}"]
        lines += [f"SKIPPED {s}" for s in skipped]
        return True, "\n".join(lines)
