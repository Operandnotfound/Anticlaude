from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class TaskGraphError(RuntimeError):
    """Raised for anything wrong with tasks.yaml."""


@dataclass
class Task:
    id: str
    name: str
    description: str = ""
    status: str = "pending"  # pending | running | completed | blocked
    depends_on: list[str] = field(default_factory=list)
    verify: list[str] = field(default_factory=list)
    max_attempts: int = 3
    attempts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "status": self.status,
            "depends_on": self.depends_on,
            "verify": self.verify,
            "max_attempts": self.max_attempts,
            "attempts": self.attempts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Task":
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            description=str(data.get("description", "")),
            status=str(data.get("status", "pending")),
            depends_on=[str(x) for x in data.get("depends_on", [])],
            verify=[str(x) for x in data.get("verify", [])],
            max_attempts=int(data.get("max_attempts", 3)),
            attempts=int(data.get("attempts", 0)),
        )


def load_task_defs(path: Path) -> list[Task]:
    """Parse tasks.yaml — the single source of truth for *what* to build."""
    if not path.exists():
        raise TaskGraphError(f"{path} not found.")

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = raw.get("tasks")
    if not isinstance(items, list) or not items:
        raise TaskGraphError(f"{path} must contain a top-level 'tasks' list.")

    tasks: list[Task] = []
    for item in items:
        if not isinstance(item, dict) or "id" not in item:
            raise TaskGraphError(f"Every task needs at least an 'id': saw {item!r}")
        tasks.append(
            Task(
                id=str(item["id"]),
                name=str(item.get("name", item["id"])),
                description=str(item.get("description", "")).strip(),
                depends_on=[str(x) for x in item.get("depends_on", [])],
                verify=[str(x) for x in item.get("verify", [])],
                max_attempts=int(item.get("max_attempts", 0)) or None,  # type: ignore[arg-type]
            )
        )

    ids = [t.id for t in tasks]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise TaskGraphError(f"Duplicate task IDs in {path}: {duplicates}")

    known = set(ids)
    for t in tasks:
        missing = [d for d in t.depends_on if d not in known]
        if missing:
            raise TaskGraphError(f"Task {t.id} depends on unknown task(s): {missing}")
        if t.id in t.depends_on:
            raise TaskGraphError(f"Task {t.id} depends on itself.")
        if t.max_attempts is None:
            t.max_attempts = 3

    cycle = find_cycle(tasks)
    if cycle:
        raise TaskGraphError(
            f"Dependency cycle detected involving task(s): {cycle}"
        )
    return tasks


def find_cycle(tasks: list[Task]) -> list[str] | None:
    """Kahn's algorithm: any task that never reaches indegree 0 is in a cycle."""
    by_id = {t.id: t for t in tasks}
    indegree = {t.id: len(set(t.depends_on)) for t in tasks}
    queue = [tid for tid, d in indegree.items() if d == 0]
    seen = 0
    while queue:
        tid = queue.pop()
        seen += 1
        for other in tasks:
            if tid in other.depends_on:
                indegree[other.id] -= 1
                if indegree[other.id] == 0:
                    queue.append(other.id)
    if seen != len(tasks):
        return sorted(set(by_id) - {t.id for t in tasks if indegree[t.id] == 0} |
                      {tid for tid, d in indegree.items() if d > 0})
    return None


def topo_order(tasks: list[Task]) -> list[Task]:
    """Stable topological order (dependencies before dependents)."""
    remaining = list(tasks)
    ordered: list[Task] = []
    done: set[str] = set()
    while remaining:
        batch = [t for t in remaining if all(d in done for d in t.depends_on)]
        if not batch:  # cycle — callers validate earlier, but stay safe
            ordered.extend(remaining)
            break
        for t in batch:
            done.add(t.id)
            ordered.append(t)
            remaining.remove(t)
    return ordered


# ---------------------------------------------------------------------------
# Runtime state (workspace/_runner_state_<name>/)
# ---------------------------------------------------------------------------

def state_dir(workspace_dir: Path) -> Path:
    """Runtime state lives NEXT TO the workspace, named per workspace so two
    projects (e.g. examples) never overwrite each other's progress. It is
    deliberately outside the workspace itself: MEMORY.md and progress JSON
    must never be committed into the project the agent is building."""
    d = workspace_dir.parent / f"_runner_state_{workspace_dir.name}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def legacy_state_dir(workspace_dir: Path) -> Path:
    """Pre-3.0 layout: a single shared _runner_state directory."""
    return workspace_dir.parent / "_runner_state"


def _atomic_json_write(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # A corrupt/interrupted state file must never wedge the runner:
        # treat it as missing and start progress over.
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_json_write(path, data)


def tasks_state_path(workspace_dir: Path) -> Path:
    return state_dir(workspace_dir) / "tasks.json"


def run_state_path(workspace_dir: Path) -> Path:
    return state_dir(workspace_dir) / "run_state.json"


def default_run_state() -> dict[str, Any]:
    return {"started_at": None, "last_task": None, "completed_tasks": [], "blocked_tasks": []}


def sync_tasks(tasks_file: Path, workspace_dir: Path, max_attempts: int) -> list[Task]:
    """Merge tasks.yaml definitions with persisted runtime progress.

    tasks.yaml says WHAT to build; tasks.json only remembers status/attempts
    so re-runs resume instead of redoing finished work. A stale/corrupt
    tasks.json degrades to a fresh start instead of crashing.
    """
    state_file = tasks_state_path(workspace_dir)
    prior_by_id: dict[str, dict[str, Any]] = {}
    if not state_file.exists():
        legacy = legacy_state_dir(workspace_dir) / "tasks.json"
        if legacy.exists():  # one-time migration from the pre-3.0 layout
            state_file.parent.mkdir(parents=True, exist_ok=True)
            try:
                state_file.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
            except OSError:
                pass

    defs = load_task_defs(tasks_file)
    raw_state = load_json(state_file, {"tasks": []})
    if isinstance(raw_state, dict):
        for item in raw_state.get("tasks", []):
            if isinstance(item, dict) and "id" in item:
                prior_by_id[str(item["id"])] = item

    for d in defs:
        prior = prior_by_id.get(d.id)
        d.max_attempts = d.max_attempts if d.max_attempts != 3 else max_attempts
        if d.max_attempts < 1:
            d.max_attempts = max_attempts
        if prior:
            status = str(prior.get("status", "pending"))
            d.status = status if status in {"pending", "running", "completed", "blocked"} else "pending"
            d.attempts = max(0, int(prior.get("attempts", 0)))
            d.max_attempts = max(d.max_attempts, int(prior.get("max_attempts", d.max_attempts)))
    return defs


def save_tasks(workspace_dir: Path, tasks: list[Task]) -> None:
    save_json(tasks_state_path(workspace_dir), {"tasks": [t.to_dict() for t in tasks]})


def load_run_state(workspace_dir: Path) -> dict[str, Any]:
    return load_json(run_state_path(workspace_dir), default_run_state())


def save_run_state(workspace_dir: Path, state: dict[str, Any]) -> None:
    save_json(run_state_path(workspace_dir), state)
