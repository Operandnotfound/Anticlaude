"""The task loop: pick ready tasks, run attempts, verify, commit, remember.

Verification commands are the source of truth. The model's opinion about
its own output is never trusted — if `pytest -q` fails, the attempt failed,
period. Everything the model or verifier produced is archived per attempt
under the state directory so failures on weak hardware can be diagnosed
without re-burning hours of CPU time.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from anticlaude import tasksdef
from anticlaude.context import append_memory
from anticlaude.engines.base import BaseEngine, EngineError
from anticlaude.shell import ensure_git_repo, git_commit_task, run_command
from anticlaude.tasksdef import Task, topo_order

logger = logging.getLogger("anticlaude")

MAX_LOGGED_OUTPUT_CHARS = 6000


def _log_cap(text: str, limit: int = MAX_LOGGED_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + "\n... [truncated] ...\n" + text[-limit:]


def _save_attempt_artifacts(cfg, task: Task, attempt_no: int, engine: BaseEngine,
                            verify_output: str | None) -> None:
    attempts_dir = tasksdef.state_dir(cfg.workspace_abs) / "attempts" / f"task_{task.id}"
    attempts_dir.mkdir(parents=True, exist_ok=True)
    try:
        if engine.last_prompt is not None:
            (attempts_dir / f"attempt_{attempt_no}.prompt.txt").write_text(
                engine.last_prompt, encoding="utf-8"
            )
        if engine.last_response is not None:
            (attempts_dir / f"attempt_{attempt_no}.response.txt").write_text(
                engine.last_response, encoding="utf-8"
            )
        if verify_output:
            (attempts_dir / f"attempt_{attempt_no}.verify.txt").write_text(
                verify_output, encoding="utf-8"
            )
    except OSError as exc:
        logger.warning("Could not write attempt artifacts: %s", exc)


def verify_task(cfg, task: Task) -> tuple[bool, str]:
    commands = task.verify or cfg.default_verify
    if not commands:
        return False, (
            "No verify commands for this task and none configured in config.yaml "
            "(project.test_command / lint_command / build_command). Add one of these "
            "so completed work can actually be checked, rather than trusted blindly."
        )

    failures: list[str] = []
    for command in commands:
        ok, output = run_command(command, cwd=cfg.workspace_abs, timeout=cfg.verify_timeout_seconds)
        if not ok:
            failures.append(f"$ {command}\n{output}")

    if failures:
        return False, "\n\n".join(failures)
    return True, "All verification commands passed."


def process_task(cfg, engine: BaseEngine, task: Task, all_tasks: list[Task],
                 state: dict[str, Any]) -> bool:
    logger.info("=" * 60)
    logger.info("Starting task %s: %s", task.id, task.name)
    logger.info("=" * 60)

    task.status = "running"
    tasksdef.save_tasks(cfg.workspace_abs, all_tasks)
    state["last_task"] = task.id
    tasksdef.save_run_state(cfg.workspace_abs, state)

    previous_failure: str | None = None

    for attempt in range(task.attempts + 1, task.max_attempts + 1):
        task.attempts = attempt
        tasksdef.save_tasks(cfg.workspace_abs, all_tasks)
        logger.info("Task %s attempt %d/%d", task.id, attempt, task.max_attempts)

        try:
            engine_ok, engine_output = engine.attempt(task, previous_failure, attempt)
        except EngineError as exc:
            engine_ok, engine_output = False, f"Engine error: {exc}"
        except Exception as exc:  # noqa: BLE001 — an engine crash is an attempt failure
            engine_ok, engine_output = False, f"Engine crashed: {type(exc).__name__}: {exc}"

        _save_attempt_artifacts(cfg, task, attempt, engine, None)

        if not engine_ok:
            logger.error(
                "Attempt %d for task %s failed:\n%s",
                attempt, task.id, _log_cap(engine_output),
            )
            previous_failure = engine_output
            append_memory(cfg.workspace_abs, task, "attempt_failed", engine_output)
            _save_attempt_artifacts(cfg, task, attempt, engine, engine_output)
            if attempt < task.max_attempts:
                continue
            task.status = "blocked"
            tasksdef.save_tasks(cfg.workspace_abs, all_tasks)
            _mark_blocked(state, task.id, cfg.workspace_abs)
            return False

        verify_ok, verify_output = verify_task(cfg, task)
        _save_attempt_artifacts(cfg, task, attempt, engine, verify_output)
        if verify_ok:
            logger.info("Task %s passed verification.", task.id)
            if not git_commit_task(cfg.workspace_abs, task.id, task.name):
                logger.warning("Verification passed, but git commit failed.")
            task.status = "completed"
            tasksdef.save_tasks(cfg.workspace_abs, all_tasks)
            completed = set(state.get("completed_tasks", []))
            completed.add(task.id)
            state["completed_tasks"] = sorted(completed)
            tasksdef.save_run_state(cfg.workspace_abs, state)
            append_memory(cfg.workspace_abs, task, "completed", verify_output)
            return True

        logger.warning(
            "Verification failed for task %s:\n%s", task.id, _log_cap(verify_output)
        )
        previous_failure = verify_output
        append_memory(cfg.workspace_abs, task, "verify_failed", verify_output)

    task.status = "blocked"
    tasksdef.save_tasks(cfg.workspace_abs, all_tasks)
    _mark_blocked(state, task.id, cfg.workspace_abs)
    logger.error("Task %s is blocked after %d attempts.", task.id, task.max_attempts)
    return False


def _mark_blocked(state: dict[str, Any], task_id: str, workspace_dir: Path) -> None:
    blocked = set(state.get("blocked_tasks", []))
    blocked.add(task_id)
    state["blocked_tasks"] = sorted(blocked)
    tasksdef.save_run_state(workspace_dir, state)


def task_is_ready(task: Task, by_id: dict[str, Task]) -> bool:
    return all(by_id[dep].status == "completed" for dep in task.depends_on)


def incomplete_deps(task: Task, by_id: dict[str, Task]) -> list[str]:
    return [d for d in task.depends_on if by_id[d].status != "completed"]


def run(cfg, only_task_id: str | None = None, with_deps: bool = False,
        skip_doctor: bool = False) -> int:
    # Imported late to avoid a circular import (doctor imports config).
    from anticlaude.doctor import doctor
    from anticlaude.engines import create_engine

    if not skip_doctor and not doctor(cfg):
        print("\nAborting before spending attempts against a broken setup.")
        print("Fix the FAIL item(s) above, or re-run with --skip-doctor to proceed anyway.")
        return 1

    try:
        engine = create_engine(cfg)
        engine.prepare()
    except EngineError as exc:
        logger.error("%s", exc)
        return 1

    ensure_git_repo(cfg.workspace_abs)

    tasks_file = cfg.root / "tasks.yaml"
    full_tasks = tasksdef.sync_tasks(tasks_file, cfg.workspace_abs, cfg.max_attempts)

    # `full_tasks` is always the persisted graph; `worklist` is what this run
    # will process. Mixing the two is what made --task corrupt state in v2.
    by_id = {t.id: t for t in full_tasks}
    worklist = full_tasks

    if only_task_id:
        if only_task_id not in by_id:
            print(f"No task with id '{only_task_id}' in {tasks_file}.")
            return 1
        if with_deps:
            closure_ids = _dependency_closure(by_id[only_task_id], full_tasks)
            worklist = [t for t in full_tasks if t.id in closure_ids]
        else:
            # Fix for the v2 crash: dependency lookups must see the whole
            # graph even when running a single task. Incomplete dependencies
            # are a clear error, not a KeyError.
            selected = by_id[only_task_id]
            missing = incomplete_deps(selected, by_id)
            if missing:
                print(
                    f"Task {only_task_id} depends on {missing}, which are not completed yet. "
                    f"Run the full pipeline, or use --with-deps to include them."
                )
                return 1
            worklist = [selected]

    state = tasksdef.load_run_state(cfg.workspace_abs)
    if state.get("started_at") is None:
        state["started_at"] = int(time.time())
        tasksdef.save_run_state(cfg.workspace_abs, state)

    logger.info(
        "Loaded %d task(s) (%d to run). Workspace: %s",
        len(full_tasks), len(worklist), cfg.workspace_abs,
    )

    while True:
        pending = [t for t in worklist if t.status in {"pending", "running"}]
        if not pending:
            break

        ready = [t for t in pending if task_is_ready(t, by_id)]
        if not ready:
            stuck = sorted(t.id for t in pending)
            blockers = sorted({d for t in pending for d in t.depends_on
                               if by_id[d].status == "blocked"})
            logger.error(
                "No executable tasks remain (blocked dependencies or a cycle): "
                "stuck=%s blocked_dependencies=%s", stuck, blockers,
            )
            break

        for task in ready:
            success = process_task(cfg, engine, task, full_tasks, state)
            if not success:
                logger.warning("Task %s is blocked. Independent tasks will continue.", task.id)

    print_summary(full_tasks)
    blocked = [t.id for t in full_tasks if t.status == "blocked"]
    completed = [t.id for t in full_tasks if t.status == "completed"]
    logger.info("Completed tasks: %s", completed or "none")
    logger.info("Blocked tasks: %s", blocked or "none")
    if blocked:
        print(f"\nBlocked task(s): {blocked}")
        print(
            f"Per-attempt prompts/responses/errors: {tasksdef.state_dir(cfg.workspace_abs) / 'attempts'}"
        )
        print("See logs/runner.log for the full error trail.")
        return 1
    return 0


def _dependency_closure(task: Task, all_tasks: list[Task]) -> set[str]:
    by_id = {t.id: t for t in all_tasks}
    wanted: set[str] = {task.id}
    stack = [task.id]
    while stack:
        current = stack.pop()
        for dep in by_id[current].depends_on:
            if dep not in wanted:
                wanted.add(dep)
                stack.append(dep)
    return wanted


def print_summary(tasks: list[Task]) -> None:
    counts: dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    print()
    print("=" * 60)
    print("ANTICLAUDE STATUS")
    print("=" * 60)
    for status in ("pending", "running", "completed", "blocked"):
        print(f"{status.capitalize():12} {counts.get(status, 0)}")
    print("=" * 60)


def list_tasks(cfg) -> int:
    tasks_file = cfg.root / "tasks.yaml"
    tasks = tasksdef.load_task_defs(tasks_file)
    prior = {t["id"]: t for t in tasksdef.load_json(
        tasksdef.tasks_state_path(cfg.workspace_abs), {"tasks": []}
    ).get("tasks", [])}
    for t in tasks:
        p = prior.get(t.id)
        if p:
            t.status = str(p.get("status", "pending"))
            t.attempts = int(p.get("attempts", 0))
    ordered = topo_order(tasks)
    print(f"{'ID':<6}{'STATUS':<12}{'ATTEMPTS':<10}{'DEPENDS ON':<16}TASK")
    for t in ordered:
        deps = ",".join(t.depends_on) or "-"
        print(f"{t.id:<6}{t.status:<12}{t.attempts}/{t.max_attempts:<8}{deps:<16}{t.name}")
        if t.verify:
            for v in t.verify:
                print(f"{'':44}verify: {v}")
    return 0


def dry_run(cfg) -> int:
    tasks_file = cfg.root / "tasks.yaml"
    tasks = topo_order(tasksdef.load_task_defs(tasks_file))
    print("DRY RUN — no model calls, no writes, no state changes.\n")
    print(f"engine:   {cfg.engine}")
    print(f"model:    {cfg.model}")
    print(f"ollama:   {cfg.ollama_url}")
    print(f"num_ctx:  {cfg.num_ctx}   workspace: {cfg.workspace_abs}")
    print(f"verify:   {cfg.default_verify or '(none configured!)'}\n")
    print("Execution order:")
    for t in tasks:
        deps = ",".join(t.depends_on) or "-"
        verify = " | ".join(t.verify or cfg.default_verify) or "(none)"
        print(f"  {t.id}. {t.name}  [deps: {deps}]  verify: {verify}")
    return 0


def reset_state(cfg) -> int:
    state_d = tasksdef.state_dir(cfg.workspace_abs)
    import shutil
    if state_d.exists():
        shutil.rmtree(state_d)
        print(f"Cleared runtime state: {state_d}")
    else:
        print(f"No runtime state to clear at {state_d}")
    print("(workspace code and git history were left untouched)")
    return 0
