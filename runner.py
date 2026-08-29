from __future__ import annotations

import argparse
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.yaml"
TASKS_DEF_FILE = ROOT / "tasks.yaml"
CONVENTIONS_FILE = ROOT / "conventions.md"
LOGS = ROOT / "logs"
LOGS.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    handlers=[
        logging.FileHandler(LOGS / "runner.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("local-coder")

# Cap how much subprocess output we dump into a single log line so one
# runaway command can't blow up the log file, while still always logging
# the reason a task failed (the old code silently dropped this).
MAX_LOGGED_OUTPUT_CHARS = 6000


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass
class Config:
    model: str = "qwen2.5-coder:3b"
    ollama_url: str = "http://127.0.0.1:11434"
    edit_format: str = "whole"
    max_attempts: int = 3
    attempt_timeout_seconds: int = 900
    workspace_dir: Path = ROOT / "workspace" / "project"
    test_command: str | None = "pytest -q"
    lint_command: str | None = None
    build_command: str | None = None

    @property
    def default_verify(self) -> list[str]:
        return [c for c in (self.test_command, self.lint_command, self.build_command) if c]


def load_config() -> Config:
    raw: dict[str, Any] = {}
    if CONFIG_FILE.exists():
        raw = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8")) or {}

    project = raw.get("project") or {}
    workspace_dir = ROOT / raw.get("workspace_dir", "workspace/project")

    cfg = Config(
        model=os.getenv("CODER_MODEL", raw.get("model", "qwen2.5-coder:3b")),
        ollama_url=os.getenv("OLLAMA_API_BASE", raw.get("ollama_url", "http://127.0.0.1:11434")),
        edit_format=os.getenv("CODER_EDIT_FORMAT", raw.get("edit_format", "whole")),
        max_attempts=int(os.getenv("CODER_MAX_ATTEMPTS", raw.get("max_attempts", 3))),
        attempt_timeout_seconds=int(raw.get("attempt_timeout_seconds", 900)),
        workspace_dir=workspace_dir,
        test_command=project.get("test_command"),
        lint_command=project.get("lint_command"),
        build_command=project.get("build_command"),
    )
    return cfg


# ---------------------------------------------------------------------------
# Task definitions (tasks.yaml) + runtime state (workspace/state/tasks.json)
# ---------------------------------------------------------------------------

@dataclass
class Task:
    id: str
    name: str
    description: str = ""
    status: str = "pending"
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


def load_task_defs() -> list[Task]:
    if not TASKS_DEF_FILE.exists():
        raise RuntimeError(f"{TASKS_DEF_FILE} not found.")

    raw = yaml.safe_load(TASKS_DEF_FILE.read_text(encoding="utf-8")) or {}
    items = raw.get("tasks")
    if not isinstance(items, list):
        raise RuntimeError(f"{TASKS_DEF_FILE} must contain a top-level 'tasks' list.")

    tasks: list[Task] = []
    for item in items:
        tasks.append(
            Task(
                id=str(item["id"]),
                name=str(item["name"]),
                description=str(item.get("description", "")).strip(),
                depends_on=[str(x) for x in item.get("depends_on", [])],
                verify=[str(x) for x in item.get("verify", [])],
            )
        )

    ids = [t.id for t in tasks]
    if len(ids) != len(set(ids)):
        raise RuntimeError("Duplicate task IDs in tasks.yaml.")

    known = set(ids)
    for t in tasks:
        missing = [d for d in t.depends_on if d not in known]
        if missing:
            raise RuntimeError(f"Task {t.id} depends on unknown task(s): {missing}")

    return tasks


def state_paths(workspace_dir: Path) -> tuple[Path, Path]:
    state_dir = workspace_dir.parent / "_runner_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "tasks.json", state_dir / "run_state.json"


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    tmp.replace(path)


def sync_tasks(config: Config, max_attempts: int) -> list[Task]:
    """tasks.yaml is the source of truth for *what* to build. This file only
    remembers *runtime progress* (status/attempts) so re-running doesn't
    redo finished work, and editing tasks.yaml doesn't require hand-editing
    a second JSON file to match (the old setup required exactly that, and
    the two had drifted out of sync)."""
    tasks_json_path, _ = state_paths(config.workspace_dir)
    defs = load_task_defs()
    prior_by_id = {t["id"]: t for t in load_json(tasks_json_path, {"tasks": []})["tasks"]} \
        if tasks_json_path.exists() else {}

    merged: list[Task] = []
    for d in defs:
        d.max_attempts = max_attempts
        prior = prior_by_id.get(d.id)
        if prior:
            d.status = prior.get("status", "pending")
            d.attempts = int(prior.get("attempts", 0))
        merged.append(d)

    save_json(tasks_json_path, {"tasks": [t.to_dict() for t in merged]})
    return merged


def save_tasks(config: Config, tasks: list[Task]) -> None:
    tasks_json_path, _ = state_paths(config.workspace_dir)
    save_json(tasks_json_path, {"tasks": [t.to_dict() for t in tasks]})


def load_run_state(config: Config) -> dict[str, Any]:
    _, run_state_path = state_paths(config.workspace_dir)
    return load_json(run_state_path, {"started_at": None, "last_task": None,
                                        "completed_tasks": [], "blocked_tasks": []})


def save_run_state(config: Config, state: dict[str, Any]) -> None:
    _, run_state_path = state_paths(config.workspace_dir)
    save_json(run_state_path, state)


# ---------------------------------------------------------------------------
# Shell / git helpers
# ---------------------------------------------------------------------------

def run_command(command: str, cwd: Path, timeout: int = 600) -> tuple[bool, str]:
    logger.info("Running: %s  (cwd=%s)", command, cwd)
    try:
        process = subprocess.run(
            command, cwd=str(cwd), shell=True, text=True, capture_output=True,
            timeout=timeout, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        msg = f"Command timed out after {timeout}s: {command}"
        logger.error(msg)
        return False, msg
    except OSError as exc:
        msg = f"Could not execute command: {exc}"
        logger.error(msg)
        return False, msg

    output = "\n".join(p for p in (process.stdout.strip(), process.stderr.strip()) if p)
    if process.returncode == 0:
        logger.info("Command passed.")
        return True, output

    logger.error("Command failed (exit %s): %s", process.returncode, command)
    return False, output


def ensure_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if (path / ".git").exists():
        return
    logger.info("Initializing git repo in %s", path)
    ok, output = run_command("git init", cwd=path)
    if not ok:
        raise RuntimeError(f"git init failed in {path}:\n{output}")


def git_commit_task(workspace_dir: Path, task: Task) -> bool:
    run_command("git add -A", cwd=workspace_dir)
    status_ok, status_output = run_command("git status --porcelain", cwd=workspace_dir)
    if not status_ok:
        return False
    if not status_output.strip():
        logger.info("No file changes to commit for task %s.", task.id)
        return True
    message = f"task({task.id}): {task.name}"
    ok, output = run_command("git commit -m " + shlex.quote(message), cwd=workspace_dir)
    if not ok:
        logger.error("git commit failed:\n%s", output)
        return False
    logger.info("Committed task %s.", task.id)
    return True


# ---------------------------------------------------------------------------
# Aider invocation
# ---------------------------------------------------------------------------

def resolve_aider() -> str | None:
    """shutil.which handles PATHEXT correctly on Windows (.exe/.cmd/.bat),
    which a bare subprocess.run(["aider", ...]) call does not always do —
    that mismatch is a common source of an aider call failing instantly
    even though typing `aider` in a terminal works fine."""
    for name in ("aider", "aider.exe", "aider.cmd", "aider.bat"):
        found = shutil.which(name)
        if found:
            return found
    return None


def read_conventions() -> str:
    return CONVENTIONS_FILE.read_text(encoding="utf-8") if CONVENTIONS_FILE.exists() else ""


def read_recent_memory(workspace_dir: Path, chars: int = 2500) -> str:
    memory_file = workspace_dir / "MEMORY.md"
    if not memory_file.exists():
        return ""
    text = memory_file.read_text(encoding="utf-8")
    return text[-chars:]


def append_memory(workspace_dir: Path, task: Task, status: str, note: str) -> None:
    memory_file = workspace_dir / "MEMORY.md"
    entry = (
        f"\n## Task {task.id}: {task.name} — {status}\n"
        f"Attempt {task.attempts}/{task.max_attempts}\n\n"
        f"{note.strip()[:1500]}\n"
    )
    with memory_file.open("a", encoding="utf-8") as f:
        f.write(entry)


def build_prompt(config: Config, task: Task, failure: str | None) -> str:
    conventions = read_conventions()
    memory = read_recent_memory(config.workspace_dir)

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
            failure[-3000:],
        ]

    parts += [
        "",
        "WORKFLOW: inspect relevant files -> implement the change -> run verification ->",
        "fix problems found -> leave unrelated files alone.",
    ]
    return "\n".join(parts)


def run_aider(config: Config, aider_path: str, prompt: str) -> tuple[bool, str]:
    command = [
        aider_path,
        "--model", f"ollama/{config.model}",
        "--edit-format", config.edit_format,
        "--yes-always",
        "--no-show-model-warnings",
        "--no-pretty",
        "--message", prompt,
    ]

    env = os.environ.copy()
    env["OLLAMA_API_BASE"] = config.ollama_url

    logger.info("Starting Aider with model ollama/%s (edit-format=%s)", config.model, config.edit_format)

    try:
        process = subprocess.run(
            command, cwd=str(config.workspace_dir), text=True, capture_output=True,
            timeout=config.attempt_timeout_seconds, encoding="utf-8", errors="replace", env=env,
        )
    except FileNotFoundError:
        return False, "Aider executable could not be run even though it was resolved on PATH."
    except subprocess.TimeoutExpired:
        return False, f"Aider exceeded the {config.attempt_timeout_seconds}s attempt timeout."
    except OSError as exc:
        return False, f"Could not start Aider: {exc}"

    output = "\n".join(p for p in (process.stdout.strip(), process.stderr.strip()) if p)

    if process.returncode != 0:
        logger.error("Aider exited with code %s.", process.returncode)
        return False, output or "(Aider produced no output — check that Ollama is running and the model is pulled.)"

    logger.info("Aider finished.")
    return True, output


def verify_task(config: Config, task: Task) -> tuple[bool, str]:
    commands = task.verify or config.default_verify
    if not commands:
        return False, (
            "No verify commands for this task and none configured in config.yaml "
            "(project.test_command / lint_command / build_command). Add one of these "
            "so completed work can actually be checked, rather than trusted blindly."
        )

    failures: list[str] = []
    for command in commands:
        ok, output = run_command(command, cwd=config.workspace_dir)
        if not ok:
            failures.append(f"$ {command}\n{output}")

    if failures:
        return False, "\n\n".join(failures)
    return True, "All verification commands passed."


# ---------------------------------------------------------------------------
# Doctor: catch setup problems before burning attempts on them
# ---------------------------------------------------------------------------

def check_ollama(config: Config) -> tuple[bool, str]:
    url = config.ollama_url.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        return False, f"Could not reach Ollama at {config.ollama_url} ({exc}). Is `ollama serve` running?"
    except json.JSONDecodeError:
        return False, f"Ollama at {config.ollama_url} responded, but not with valid JSON."

    names = {m.get("name", "") for m in data.get("models", [])}
    base = config.model.split(":")[0]
    if any(n == config.model or n.startswith(base + ":") for n in names):
        return True, f"Ollama reachable; model '{config.model}' is available."
    return False, (
        f"Ollama reachable, but '{config.model}' was not found in `ollama list`. "
        f"Run: ollama pull {config.model}"
    )


def doctor(config: Config) -> bool:
    print("=" * 60)
    print("LOCAL CODER — ENVIRONMENT CHECK")
    print("=" * 60)

    all_ok = True

    git_path = shutil.which("git")
    print(f"[{'OK' if git_path else 'FAIL'}] git on PATH: {git_path or 'not found'}")
    all_ok &= bool(git_path)

    aider_path = resolve_aider()
    print(f"[{'OK' if aider_path else 'FAIL'}] aider on PATH: {aider_path or 'not found — pip install aider-chat'}")
    all_ok &= bool(aider_path)

    if aider_path:
        ok, output = run_command(f'"{aider_path}" --version', cwd=ROOT, timeout=30)
        print(f"[{'OK' if ok else 'FAIL'}] aider --version: {output.strip() or '(no output)'}")
        all_ok &= ok

    ok, msg = check_ollama(config)
    print(f"[{'OK' if ok else 'FAIL'}] {msg}")
    all_ok &= ok

    print("=" * 60)
    print("All checks passed." if all_ok else "Fix the FAIL items above before running tasks.")
    print("=" * 60)
    return all_ok


# ---------------------------------------------------------------------------
# Task loop
# ---------------------------------------------------------------------------

def task_is_ready(task: Task, by_id: dict[str, Task]) -> bool:
    return all(by_id[dep].status == "completed" for dep in task.depends_on)


def process_task(config: Config, aider_path: str, task: Task, all_tasks: list[Task], state: dict[str, Any]) -> bool:
    logger.info("=" * 60)
    logger.info("Starting task %s: %s", task.id, task.name)
    logger.info("=" * 60)

    task.status = "running"
    save_tasks(config, all_tasks)
    state["last_task"] = task.id
    save_run_state(config, state)

    previous_failure: str | None = None

    for attempt in range(task.attempts + 1, task.max_attempts + 1):
        task.attempts = attempt
        save_tasks(config, all_tasks)
        logger.info("Task %s attempt %d/%d", task.id, attempt, task.max_attempts)

        prompt = build_prompt(config, task, previous_failure)
        aider_ok, aider_output = run_aider(config, aider_path, prompt)

        if not aider_ok:
            # Always surface the real reason — the previous version dropped
            # this on the floor, which is exactly why the failures looked
            # like an unexplained instant crash instead of an actionable error.
            logger.error(
                "Aider failed on task %s (attempt %d):\n%s",
                task.id, attempt, aider_output[:MAX_LOGGED_OUTPUT_CHARS],
            )
            previous_failure = aider_output
            append_memory(config.workspace_dir, task, "aider_failed", aider_output)
            if attempt < task.max_attempts:
                continue
            task.status = "blocked"
            save_tasks(config, all_tasks)
            return False

        verify_ok, verify_output = verify_task(config, task)
        if verify_ok:
            logger.info("Task %s passed verification.", task.id)
            if not git_commit_task(config.workspace_dir, task):
                logger.warning("Verification passed, but git commit failed.")
            task.status = "completed"
            save_tasks(config, all_tasks)
            completed = set(state.get("completed_tasks", []))
            completed.add(task.id)
            state["completed_tasks"] = sorted(completed)
            save_run_state(config, state)
            append_memory(config.workspace_dir, task, "completed", verify_output)
            return True

        logger.warning("Verification failed for task %s:\n%s", task.id, verify_output[:MAX_LOGGED_OUTPUT_CHARS])
        previous_failure = verify_output
        append_memory(config.workspace_dir, task, "verify_failed", verify_output)

    task.status = "blocked"
    save_tasks(config, all_tasks)
    blocked = set(state.get("blocked_tasks", []))
    blocked.add(task.id)
    state["blocked_tasks"] = sorted(blocked)
    save_run_state(config, state)
    logger.error("Task %s is blocked after %d attempts.", task.id, task.max_attempts)
    return False


def print_summary(tasks: list[Task]) -> None:
    counts: dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    print()
    print("=" * 60)
    print("LOCAL CODER STATUS")
    print("=" * 60)
    for status in ("pending", "running", "completed", "blocked"):
        print(f"{status.capitalize():12} {counts.get(status, 0)}")
    print("=" * 60)


def run(config: Config, only_task_id: str | None, skip_doctor: bool) -> int:
    if not skip_doctor and not doctor(config):
        print("\nAborting before spending attempts against a broken setup.")
        print("Fix the FAIL item(s) above, or re-run with --skip-doctor to proceed anyway.")
        return 1

    aider_path = resolve_aider()
    if not aider_path:
        logger.error("aider not found on PATH; cannot continue.")
        return 1

    ensure_git_repo(config.workspace_dir)

    all_tasks = sync_tasks(config, config.max_attempts)
    if only_task_id:
        all_tasks = [t for t in all_tasks if t.id == only_task_id]
        if not all_tasks:
            print(f"No task with id '{only_task_id}' in tasks.yaml.")
            return 1

    state = load_run_state(config)
    if state.get("started_at") is None:
        state["started_at"] = int(time.time())
        save_run_state(config, state)

    by_id = {t.id: t for t in all_tasks}
    logger.info("Loaded %d task(s). Workspace: %s", len(all_tasks), config.workspace_dir)

    while True:
        pending = [t for t in all_tasks if t.status in {"pending", "running"}]
        if not pending:
            break

        ready = [t for t in pending if task_is_ready(t, by_id)]
        if not ready:
            logger.error(
                "No executable tasks remain (dependency cycle or blocked dependency): %s",
                [t.id for t in pending],
            )
            break

        for task in ready:
            success = process_task(config, aider_path, task, all_tasks, state)
            if not success:
                logger.warning("Task %s is blocked. Independent tasks will continue.", task.id)

    print_summary(all_tasks)
    completed = [t.id for t in all_tasks if t.status == "completed"]
    blocked = [t.id for t in all_tasks if t.status == "blocked"]
    logger.info("Completed tasks: %s", completed or "none")
    logger.info("Blocked tasks: %s", blocked or "none")
    if blocked:
        print(f"\nBlocked task(s): {blocked}")
        print(f"See {config.workspace_dir / 'MEMORY.md'} and logs/runner.log for the actual error.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Local Coder — autonomous local task runner for Aider + Ollama.")
    parser.add_argument("--doctor", action="store_true", help="Run environment checks only, then exit.")
    parser.add_argument("--task", help="Run only this task id (still requires its dependencies to be completed).")
    parser.add_argument("--skip-doctor", action="store_true", help="Skip the environment preflight check.")
    args = parser.parse_args()

    config = load_config()

    if args.doctor:
        return 0 if doctor(config) else 1

    return run(config, only_task_id=args.task, skip_doctor=args.skip_doctor)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        logger.warning("Interrupted. State has been preserved. Run runner.py again to resume.")
        sys.exit(130)
    except Exception:
        logger.exception("Fatal runner error.")
        sys.exit(1)
