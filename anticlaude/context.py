from __future__ import annotations

from pathlib import Path

from anticlaude.tasksdef import Task, state_dir

CONVENTIONS_NAME = "conventions.md"
MEMORY_NAME = "MEMORY.md"

CONVENTIONS_CAP_CHARS = 3000
# MEMORY.md is append-only history. Old entries are trimmed so the prompt
# budget (and RAM/disk) stay bounded no matter how many attempts happen.
MEMORY_ROTATE_AT = 12000
MEMORY_KEEP_CHARS = 8000


def conventions_path(root: Path) -> Path:
    return root / CONVENTIONS_NAME


def memory_path(workspace_dir: Path) -> Path:
    # Deliberately OUTSIDE the workspace: project memory is runner bookkeeping
    # and must not be committed into the project the agent is building.
    return state_dir(workspace_dir) / MEMORY_NAME


def read_conventions(root: Path, cap: int = CONVENTIONS_CAP_CHARS) -> str:
    path = conventions_path(root)
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if len(text) > cap:
        text = text[:cap] + "\n... (conventions truncated)"
    return text


def read_recent_memory(workspace_dir: Path, chars: int = 2500) -> str:
    path = memory_path(workspace_dir)
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    if len(text) <= chars:
        return text
    # Cut at a section boundary when possible so we never start mid-entry.
    tail = text[-chars:]
    marker = tail.find("\n## ")
    return tail[marker:] if marker != -1 else tail


def append_memory(workspace_dir: Path, task: Task, status: str, note: str) -> None:
    path = memory_path(workspace_dir)
    entry = (
        f"\n## Task {task.id}: {task.name} — {status}\n"
        f"Attempt {task.attempts}/{task.max_attempts}\n\n"
        f"{note.strip()[:1500]}\n"
    )
    with path.open("a", encoding="utf-8") as f:
        f.write(entry)

    text = path.read_text(encoding="utf-8", errors="replace")
    if len(text) > MEMORY_ROTATE_AT:
        trimmed = (
            "<!-- older memory trimmed to stay within the prompt budget -->\n"
            + text[-MEMORY_KEEP_CHARS:]
        )
        marker = trimmed.find("\n## ")
        if marker > 0:
            trimmed = trimmed[marker:]
        path.write_text(trimmed, encoding="utf-8")
