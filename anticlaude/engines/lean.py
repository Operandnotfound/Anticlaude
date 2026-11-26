"""The lean engine: a built-in coding agent that talks to Ollama directly.

Why it exists: aider-chat pulls in ~100 dependencies (litellm, openai, tree-
sitter, ...). On the weakest hardware Anticlaude targets, just *installing*
aider is a barrier. The lean engine needs nothing but Python's stdlib and
PyYAML, keeps the prompt inside a small context window, and streams progress
so a slow CPU run never looks hung.

It is intentionally simple — whole-file edits only, no repo map, no tools —
because 0.5b–3b local models are bad at diff formats and tool calls, and
good at "rewrite this file completely".
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from anticlaude import ollama
from anticlaude.context import read_conventions, read_recent_memory
from anticlaude.engines.base import BaseEngine, EngineError
from anticlaude.fileblocks import apply_file_blocks, parse_file_blocks
from anticlaude.tasksdef import Task

logger = logging.getLogger("anticlaude")

SKIP_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "env", "node_modules",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".idea", ".vscode",
    "dist", "build", "htmlcov", ".eggs", "*.egg-info", "logs", ".aider*",
}
SKIP_SUFFIXES = (
    ".pyc", ".pyo", ".sqlite3", ".db", ".lock", ".png", ".jpg", ".jpeg",
    ".gif", ".ico", ".woff", ".woff2", ".ttf", ".pdf", ".zip", ".gz", ".so",
    ".class", ".bin", ".coverage",
)
SKIP_NAMES = {".env", ".coverage", "poetry.lock", "package-lock.json", "uv.lock"}
MAX_TREE_ENTRIES = 250

SYSTEM_PROMPT = """You are the coding worker inside a fully local autonomous software engineering system. You work offline on the repository described by the user.

STRICT OUTPUT CONTRACT:
1. Start with a short PLAN (max 8 lines).
2. Then output EVERY file you create or change as a complete fenced code block, exactly in this form:
```python path=relative/path/from/repo/root.py
...FULL file content...
```
3. Full file content ONLY — never diffs, never "unchanged", never "..." placeholders.
4. Change only files the task requires. Match the project's existing style.
5. Output nothing after the last code block."""

OUTPUT_RULES = (
    "OUTPUT RULES: reply with PLAN first, then complete fenced code blocks "
    "(```lang path=rel/path) for every file you create or change. Full files only. No prose after the last block."
)


def _iter_workspace_files(workspace: Path):
    if not workspace.exists():
        return
    # os.walk (not Path.walk, which needs 3.12): Anticlaude promises 3.10+.
    for current_dir, dir_names, file_names in os.walk(workspace):
        dir_names[:] = sorted(
            d for d in dir_names if d not in SKIP_DIRS and not d.endswith(".egg-info")
        )
        for name in sorted(file_names):
            path = Path(current_dir) / name
            rel = path.relative_to(workspace).as_posix()
            if name in SKIP_NAMES or name.endswith(".egg-info"):
                continue
            if path.suffix.lower() in SKIP_SUFFIXES:
                continue
            yield rel, path


def _is_text(path: Path) -> bool:
    try:
        head = path.open("rb").read(1024)
    except OSError:
        return False
    if b"\0" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def extract_failure_paths(failure: str | None, workspace: Path) -> list[str]:
    """Best-effort: which existing files does the failure output point at?
    Those get priority (and a larger size allowance) in the next prompt."""
    if not failure:
        return []
    candidates: list[str] = []
    for token in re_path_tokens(failure):
        rel = token.replace("\\", "/")
        if (workspace / rel).exists() and rel not in candidates:
            candidates.append(rel)
    return candidates[:8]


_PATH_TOKEN_RE = re.compile(r"[\w./\\-]+\.[A-Za-z]{1,8}\b")


def re_path_tokens(text: str) -> list[str]:
    return _PATH_TOKEN_RE.findall(text)


def build_context(workspace: Path, budget: int, per_file: int,
                  priority_paths: list[str]) -> tuple[str, int]:
    """Tree (paths+sizes) plus the contents of small text files.

    Priority paths (usually files named in a failure report) are inlined
    first with a 2x size allowance, then everything else fits as the budget
    allows. Returns (context_text, chars_used).
    """
    files = list(_iter_workspace_files(workspace))
    tree_lines: list[str] = ["PROJECT TREE (relative paths, size in chars):"]
    contents: list[str] = []
    used = 0

    info: dict[str, int] = {}
    for rel, path in files[:MAX_TREE_ENTRIES]:
        try:
            info[rel] = path.stat().st_size
        except OSError:
            info[rel] = 0

    for rel in sorted(info):
        tree_lines.append(f"  {rel} ({info[rel]} chars)")

    remaining = budget

    def include(rel: str, allowance: int) -> None:
        nonlocal remaining
        path = workspace / rel
        if not _is_text(path):
            return
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        if len(text) > allowance or len(text) > remaining:
            contents.append(
                f"===== {rel} =====\n(file is {len(text)} chars; too big for this "
                f"prompt — rely on the tree above, or edit carefully)\n"
            )
            return
        contents.append(f"===== {rel} =====\n{text}\n")
        remaining -= len(text)

    # 1) files the failure report points at, then everything else
    for rel in priority_paths:
        if rel in info and remaining > 0:
            include(rel, per_file * 2)
    for rel in sorted(info):
        if remaining <= 0:
            break
        if rel in priority_paths:
            continue
        include(rel, per_file)

    return "\n".join(tree_lines) + "\n\n" + "\n".join(contents), budget - remaining


def build_messages(cfg, workspace: Path, task: Task, failure: str | None) -> list[dict[str, str]]:
    priority = extract_failure_paths(failure, workspace)
    context_text, used = build_context(
        workspace, cfg.context_budget_chars, cfg.per_file_chars, priority
    )

    sections = [context_text]
    conventions = read_conventions(cfg.root)
    if conventions:
        sections.append("PROJECT CONVENTIONS:\n" + conventions)
    memory = read_recent_memory(workspace)
    if memory:
        sections.append("RECENT PROJECT MEMORY (results of previous tasks):\n" + memory)

    task_section = f"TASK {task.id}: {task.name}\n\n{task.description or '(no description)'}"
    if failure:
        task_section += (
            "\n\nTHE PREVIOUS ATTEMPT FAILED. Here is the actual verification output. "
            "Fix the real errors; do not rewrite unrelated code.\n\n"
            "VERIFICATION / ERROR OUTPUT:\n" + failure[-cfg.failure_tail_chars:]
        )
    sections.append(task_section)
    sections.append(OUTPUT_RULES)

    user_text = "\n\n".join(s for s in sections if s)
    approx_tokens = (len(SYSTEM_PROMPT) + len(user_text)) // 4
    logger.info(
        "Prompt: %d chars context (+%d conventions/memory/etc), ~%d tokens of %d ctx",
        used, len(user_text) - used, approx_tokens, cfg.num_ctx,
    )
    if approx_tokens > int(cfg.num_ctx * 0.75):
        logger.warning(
            "Prompt may exceed ~75%% of num_ctx=%d — output could be truncated. "
            "Raise num_ctx (if RAM allows) or lower context_budget_chars.",
            cfg.num_ctx,
        )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_text},
    ]


class LeanEngine(BaseEngine):
    name = "lean"

    def prepare(self) -> None:
        ok, msg = ollama.check_ollama(self.cfg)
        if not ok:
            raise EngineError(msg)

    def attempt(self, task: Task, failure: str | None, attempt_no: int) -> tuple[bool, str]:
        messages = build_messages(self.cfg, self.cfg.workspace_abs, task, failure)
        self.last_prompt = messages[1]["content"]

        deadline = time.monotonic() + self.cfg.attempt_timeout_seconds
        started = time.monotonic()
        last_logged = 0

        def on_progress(chars: int) -> None:
            nonlocal last_logged
            if chars - last_logged >= 1000:
                last_logged = chars
                logger.info("  ... model generated %d chars", chars)

        content, stats = ollama.chat(self.cfg, messages, on_progress=on_progress, deadline=deadline)
        self.last_response = content

        elapsed = time.monotonic() - started
        rate = ""
        if stats.get("eval_count") and stats.get("eval_duration_ns"):
            tps = stats["eval_count"] / (stats["eval_duration_ns"] / 1e9)
            rate = f" ({stats['eval_count']} tokens, {tps:.1f} tok/s)"
        logger.info("Model finished in %.1fs%s", elapsed, rate)

        blocks = parse_file_blocks(content)
        if not blocks:
            return False, (
                "Model produced no parsable file blocks. Output must contain fenced "
                "code blocks like ```python path=app/main.py. Response started with: "
                + content[:400]
            )

        written, skipped = apply_file_blocks(self.cfg.workspace_abs, blocks)
        transcript_lines = [f"Wrote {len(written)} file(s): {', '.join(written) or '(none)'}"]
        for skip in skipped:
            transcript_lines.append(f"SKIPPED {skip}")
        plan = _extract_plan(content)
        if plan:
            transcript_lines.append("Model plan: " + plan[:400])
        return True, "\n".join(transcript_lines)


def _extract_plan(content: str) -> str:
    """Grab the model's PLAN section (first lines before the first fence)."""
    fence_at = content.find("```")
    head = content if fence_at == -1 else content[:fence_at]
    lines = [ln.strip() for ln in head.strip().splitlines() if ln.strip()]
    if lines and lines[0].upper().startswith("PLAN"):
        lines = lines[1:]
    return " ".join(lines[:8])
