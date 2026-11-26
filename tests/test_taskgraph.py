import pytest

from anticlaude.tasksdef import (
    Task,
    find_cycle,
    load_task_defs,
    load_json,
    save_json,
    state_dir,
    sync_tasks,
    tasks_state_path,
    topo_order,
)


def write_tasks(tmp_path, text):
    path = tmp_path / "tasks.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_valid_graph(tmp_path):
    path = write_tasks(
        tmp_path,
        """
tasks:
  - id: "1"
    name: one
    verify: [pytest -q]
  - id: "2"
    name: two
    depends_on: ["1"]
""",
    )
    tasks = load_task_defs(path)
    assert [t.id for t in tasks] == ["1", "2"]
    assert tasks[1].depends_on == ["1"]


def test_duplicate_ids_rejected(tmp_path):
    path = write_tasks(
        tmp_path,
        """
tasks:
  - id: "1"
    name: one
  - id: "1"
    name: one again
""",
    )
    with pytest.raises(Exception):
        load_task_defs(path)


def test_unknown_dependency_rejected(tmp_path):
    path = write_tasks(
        tmp_path,
        """
tasks:
  - id: "1"
    name: one
    depends_on: ["ghost"]
""",
    )
    with pytest.raises(Exception):
        load_task_defs(path)


def test_cycle_detected(tmp_path):
    path = write_tasks(
        tmp_path,
        """
tasks:
  - id: "1"
    name: one
    depends_on: ["2"]
  - id: "2"
    name: two
    depends_on: ["1"]
""",
    )
    with pytest.raises(Exception):
        load_task_defs(path)


def test_find_cycle_direct():
    tasks = [
        Task(id="1", name="1", depends_on=["2"]),
        Task(id="2", name="2", depends_on=["1"]),
        Task(id="3", name="3"),
    ]
    assert find_cycle(tasks) is not None
    assert find_cycle([Task(id="1", name="1"), Task(id="2", name="2", depends_on=["1"])]) is None


def test_topo_order_respects_dependencies():
    tasks = [
        Task(id="3", name="c", depends_on=["1"]),
        Task(id="1", name="a"),
        Task(id="2", name="b", depends_on=["3"]),
    ]
    ids = [t.id for t in topo_order(tasks)]
    assert ids.index("1") < ids.index("3") < ids.index("2")


def test_sync_tasks_persists_and_resumes(tmp_path):
    path = write_tasks(
        tmp_path,
        """
tasks:
  - id: "1"
    name: one
  - id: "2"
    name: two
    depends_on: ["1"]
""",
    )
    workspace = tmp_path / "ws" / "proj"
    tasks = sync_tasks(path, workspace, max_attempts=3)
    assert all(t.status == "pending" for t in tasks)

    tasks[0].status = "completed"
    tasks[0].attempts = 1
    tasks[1].status = "blocked"
    tasks[1].attempts = 3
    from anticlaude.tasksdef import save_tasks
    save_tasks(workspace, tasks)

    resumed = sync_tasks(path, workspace, max_attempts=3)
    assert resumed[0].status == "completed"
    assert resumed[0].attempts == 1
    assert resumed[1].status == "blocked"


def test_sync_survives_corrupt_state(tmp_path):
    path = write_tasks(tmp_path, "tasks:\n  - id: '1'\n    name: one\n")
    workspace = tmp_path / "ws" / "proj"
    state_file = tasks_state_path(workspace)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("{ this is not json", encoding="utf-8")
    tasks = sync_tasks(path, workspace, max_attempts=3)
    assert tasks[0].status == "pending"


def test_state_dir_is_per_workspace_and_outside_it(tmp_path):
    ws1 = tmp_path / "ws" / "alpha"
    ws2 = tmp_path / "ws" / "beta"
    assert state_dir(ws1) != state_dir(ws2)
    assert state_dir(ws1) not in ws1.parents
    assert state_dir(ws1).name == "_runner_state_alpha"


def test_legacy_state_migrated(tmp_path):
    path = write_tasks(tmp_path, "tasks:\n  - id: '1'\n    name: one\n")
    workspace = tmp_path / "ws" / "proj"
    legacy = tmp_path / "ws" / "_runner_state"
    legacy.mkdir(parents=True)
    (legacy / "tasks.json").write_text(
        '{"tasks": [{"id": "1", "status": "completed", "attempts": 2}]}',
        encoding="utf-8",
    )
    tasks = sync_tasks(path, workspace, max_attempts=3)
    assert tasks[0].status == "completed"
    assert tasks_state_path(workspace).exists()


def test_json_roundtrip_and_corrupt_default(tmp_path):
    file = tmp_path / "data.json"
    save_json(file, {"a": 1})
    assert load_json(file, None) == {"a": 1}
    file.write_text("garbage{", encoding="utf-8")
    assert load_json(file, {"default": True}) == {"default": True}
    assert load_json(tmp_path / "missing.json", 42) == 42
