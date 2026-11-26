"""End-to-end tests of the runner loop, driven by the mock engine (no model).

These exercise the real pipeline: task graph sync, dependency ordering,
prompt-free attempts, verification, retries with failure feedback, git
commits per task, runtime state, and the CLI-facing entry points.
"""
import subprocess
from pathlib import Path

import pytest

from anticlaude.config import load_config
from anticlaude.doctor import doctor
from anticlaude import tasksdef
from anticlaude.runnerloop import run


def make_project(tmp_path: Path, tasks_yaml: str, mock: dict[str, str]) -> Path:
    (tmp_path / "mock").mkdir()
    for name, text in mock.items():
        (tmp_path / "mock" / f"{name}.txt").write_text(text, encoding="utf-8")
    (tmp_path / "tasks.yaml").write_text(tasks_yaml, encoding="utf-8")
    (tmp_path / "config.yaml").write_text(
        "engine: mock\nworkspace_dir: workspace/proj\nmax_attempts: 3\n",
        encoding="utf-8",
    )
    return tmp_path


def git_log(workspace: Path) -> list[str]:
    out = subprocess.run(
        ["git", "log", "--format=%s"], cwd=workspace, capture_output=True, text=True
    )
    return [line for line in out.stdout.splitlines() if line.strip()]


FULL_BLOCK = (
    "PLAN: write it\n"
    "```python path=calc.py\ndef add(a, b):\n    return a + b\n```\n"
    "```python path=tests/__init__.py\n```\n"
    "```python path=tests/test_calc.py\nimport unittest\n\nfrom calc import add\n\n"
    "class TestAdd(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n```\n"
)


def test_full_pipeline_commits_per_task(tmp_path):
    root = make_project(
        tmp_path,
        """
tasks:
  - id: "1"
    name: core
    verify: ["python3 -m unittest"]
""",
        {"1": FULL_BLOCK},
    )
    cfg = load_config(root)
    exit_code = run(cfg, skip_doctor=True)
    assert exit_code == 0
    ws = cfg.workspace_abs
    assert (ws / "calc.py").exists()
    assert git_log(ws) == ["task(1): core"]


def test_retry_after_failed_verification_then_self_correct(tmp_path):
    broken = (
        "PLAN: oops\n"
        "```python path=calc.py\ndef add(a, b):\n    return a - b  # wrong\n```\n"
        "```python path=tests/__init__.py\n```\n"
        "```python path=tests/test_calc.py\nimport unittest\n\nfrom calc import add\n\n"
        "class TestAdd(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n```\n"
    )
    fixed = (
        "PLAN: fix the sign per verification output\n"
        "```python path=calc.py\ndef add(a, b):\n    return a + b\n```\n"
    )
    root = make_project(
        tmp_path,
        """
tasks:
  - id: "1"
    name: core
    verify: ["python3 -m unittest"]
""",
        {"1": broken, "1.2": fixed},
    )
    cfg = load_config(root)
    exit_code = run(cfg, skip_doctor=True)
    assert exit_code == 0
    tasks = tasksdef.load_json(tasksdef.tasks_state_path(cfg.workspace_abs), {})["tasks"]
    assert tasks[0]["status"] == "completed"
    assert tasks[0]["attempts"] == 2
    assert (cfg.workspace_abs / "calc.py").read_text().count("return a + b") == 1
    # attempt artifacts archived for post-mortem
    attempts = tasksdef.state_dir(cfg.workspace_abs) / "attempts" / "task_1"
    assert (attempts / "attempt_1.verify.txt").exists()
    assert (attempts / "attempt_2.response.txt").exists()


def test_blocked_task_fails_run_and_keeps_independent_tasks(tmp_path):
    # Fails verification on every attempt (never fixes the bug).
    never = (
        "PLAN: stub\n"
        "```python path=calc.py\ndef add(a, b):\n    return 0\n```\n"
        "```python path=tests/__init__.py\n```\n"
        "```python path=tests/test_calc.py\nimport unittest\n\nfrom calc import add\n\n"
        "class TestAdd(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n```\n"
    )
    independent = (
        "PLAN: fine\n"
        "```python path=other.py\nX = 1\n```\n"
        "```python path=test_other.py\nimport unittest\n\nfrom other import X\n\n"
        "class TestOther(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(X, 1)\n```\n"
    )
    root = make_project(
        tmp_path,
        """
tasks:
  - id: "1"
    name: broken
    verify: ["python3 -m unittest"]
  - id: "2"
    name: fine
    verify: ["python3 -m unittest test_other"]
  - id: "3"
    name: dependent
    depends_on: ["1"]
""",
        {"1": never, "2": independent},
    )
    cfg = load_config(root)
    exit_code = run(cfg, skip_doctor=True)
    assert exit_code == 1  # blocked tasks are a non-zero exit for CI
    tasks = {t["id"]: t for t in tasksdef.load_json(
        tasksdef.tasks_state_path(cfg.workspace_abs), {})["tasks"]}
    assert tasks["1"]["status"] == "blocked"
    assert tasks["2"]["status"] == "completed"
    assert tasks["3"]["status"] == "pending"  # never attempted


def test_resume_does_not_redo_completed_tasks(tmp_path):
    root = make_project(
        tmp_path,
        """
tasks:
  - id: "1"
    name: core
    verify: ["python3 -m unittest"]
""",
        {"1": FULL_BLOCK},
    )
    cfg = load_config(root)
    assert run(cfg, skip_doctor=True) == 0
    assert git_log(cfg.workspace_abs) == ["task(1): core"]

    # Second run: nothing left to do, nothing new committed.
    assert run(cfg, skip_doctor=True) == 0
    assert git_log(cfg.workspace_abs) == ["task(1): core"]


def test_task_flag_requires_completed_deps(tmp_path):
    root = make_project(
        tmp_path,
        """
tasks:
  - id: "1"
    name: core
  - id: "2"
    name: dependent
    depends_on: ["1"]
""",
        {"2": FULL_BLOCK},
    )
    cfg = load_config(root)
    # The v2 code crashed here with KeyError; now it is a clean error.
    assert run(cfg, only_task_id="2", skip_doctor=True) == 1


def test_with_deps_runs_the_dependency_closure(tmp_path):
    root = make_project(
        tmp_path,
        """
tasks:
  - id: "1"
    name: core
    verify: ["python3 -m unittest"]
  - id: "2"
    name: dependent
    depends_on: ["1"]
    verify: ["python3 -m unittest"]
  - id: "3"
    name: unrelated
""",
        {"1": FULL_BLOCK, "2": FULL_BLOCK},
    )
    cfg = load_config(root)
    assert run(cfg, only_task_id="2", with_deps=True, skip_doctor=True) == 0
    tasks = {t["id"]: t for t in tasksdef.load_json(
        tasksdef.tasks_state_path(cfg.workspace_abs), {})["tasks"]}
    assert tasks["1"]["status"] == "completed"
    assert tasks["2"]["status"] == "completed"
    assert tasks["3"]["status"] == "pending"  # untouched


def test_dependency_cycle_cleanly_detected(tmp_path):
    root = make_project(
        tmp_path,
        """
tasks:
  - id: "1"
    name: a
    depends_on: ["2"]
  - id: "2"
    name: b
    depends_on: ["1"]
""",
        {},
    )
    cfg = load_config(root)
    with pytest.raises(Exception):
        run(cfg, skip_doctor=True)


def test_doctor_passes_for_mock_engine(tmp_path, capsys):
    root = make_project(tmp_path, "tasks:\n  - id: '1'\n    name: x\n", {"1": "hi"})
    cfg = load_config(root)
    assert doctor(cfg) is True
    assert "All checks passed" in capsys.readouterr().out


def test_doctor_fails_when_mock_scripts_missing(tmp_path, capsys):
    root = tmp_path
    (tmp_path / "tasks.yaml").write_text("tasks:\n  - id: '1'\n    name: x\n", encoding="utf-8")
    (tmp_path / "config.yaml").write_text(
        "engine: mock\nmock_script_dir: mock\n", encoding="utf-8"
    )
    cfg = load_config(root)
    assert doctor(cfg) is False
    assert "FAIL" in capsys.readouterr().out


def test_memory_stays_outside_workspace_and_rotates(tmp_path):
    from anticlaude.context import append_memory, memory_path, read_recent_memory

    root = make_project(
        tmp_path,
        "tasks:\n  - id: '1'\n    name: x\n    verify: ['python3 -m unittest']\n",
        {"1": FULL_BLOCK},
    )
    cfg = load_config(root)
    assert run(cfg, skip_doctor=True) == 0

    task = tasksdef.load_task_defs(root / "tasks.yaml")[0]
    for i in range(200):
        append_memory(cfg.workspace_abs, task, "completed", f"entry {i} " + "x" * 500)
    mem_file = memory_path(cfg.workspace_abs)
    assert mem_file.exists()
    assert len(mem_file.read_text(encoding="utf-8")) < 20000
    assert not (cfg.workspace_abs / "MEMORY.md").exists()  # project stays clean
    assert len(read_recent_memory(cfg.workspace_abs, chars=100)) <= 100 + 200
