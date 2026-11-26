"""Lean engine tests: context building, prompt assembly, and a full attempt
against a fake streaming Ollama."""
from pathlib import Path

from anticlaude.config import Config
from anticlaude.engines.lean import (
    LeanEngine,
    build_context,
    build_messages,
    extract_failure_paths,
)
from anticlaude.tasksdef import Task
from tests.test_ollama_client import FakeOllama


def make_cfg(tmp_path, url) -> Config:
    return Config(root=tmp_path, workspace_dir=tmp_path / "ws", ollama_url=url,
                  idle_timeout_seconds=2, request_retries=0)


def test_build_context_budget_and_priority(tmp_path):
    ws = tmp_path / "ws"
    (ws / "app").mkdir(parents=True)
    (ws / "app" / "main.py").write_text("print('main')\n", encoding="utf-8")
    (ws / "tests").mkdir()
    (ws / "tests" / "test_x.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "junk.dat").write_bytes(b"\0\1\2binary")

    context, used = build_context(ws, budget=6000, per_file=1500, priority_paths=[])
    assert "app/main.py" in context
    assert "tests/test_x.py" in context
    assert "print('main')" in context
    assert "junk.dat" in context   # listed in the tree...
    assert "\x00" not in context   # ...but binary contents never inlined


def test_build_context_tiny_budget_omits_contents(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    big = ws / "big.py"
    big.write_text("x = " + "1" * 5000, encoding="utf-8")
    context, _ = build_context(ws, budget=100, per_file=1500, priority_paths=[])
    assert "big.py" in context          # tree entry present
    assert "too big for this prompt" in context


def test_extract_failure_paths_only_existing(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("x=1\n", encoding="utf-8")
    failure = "ERROR: app.py line 2, and missing_file.py is not real"
    paths = extract_failure_paths(failure, ws)
    assert paths == ["app.py"]


def test_build_messages_includes_conventions_and_failure(tmp_path):
    (tmp_path / "conventions.md").write_text("- keep it small\n", encoding="utf-8")
    cfg = make_cfg(tmp_path, "http://127.0.0.1:1")
    task = Task(id="7", name="add thing", description="make it work")
    messages = build_messages(cfg, cfg.workspace_abs, task, failure="pytest failed")
    assert messages[0]["role"] == "system"
    assert "keep it small" in messages[1]["content"]
    assert "TASK 7" in messages[1]["content"]
    assert "pytest failed" in messages[1]["content"]
    assert "path=relative/path" in messages[0]["content"]  # output contract taught


def test_attempt_writes_files_from_model_output(tmp_path):
    response = (
        "PLAN: create two files.\n"
        "```python path=lib.py\nVALUE = 42\n```\n"
        "```python path=tests/test_lib.py\nfrom lib import VALUE\n\n"
        "def test_value():\n    assert VALUE == 42\n```\n"
        "All done!\n"
    )
    server = FakeOllama([response[:40], response[40:]])
    try:
        cfg = make_cfg(tmp_path, server.url)
        engine = LeanEngine(cfg)
        task = Task(id="1", name="core", description="write lib")
        ok, transcript = engine.attempt(task, failure=None, attempt_no=1)
        assert ok, transcript
        assert (cfg.workspace_abs / "lib.py").read_text() == "VALUE = 42"
        assert "tests/test_lib.py" in transcript
        assert engine.last_prompt is not None
        assert engine.last_response == response
    finally:
        server.stop()


def test_attempt_fails_when_no_file_blocks(tmp_path):
    server = FakeOllama(["I cannot do that, sorry!"])
    try:
        cfg = make_cfg(tmp_path, server.url)
        engine = LeanEngine(cfg)
        task = Task(id="1", name="core", description="write lib")
        ok, transcript = engine.attempt(task, failure=None, attempt_no=1)
        assert not ok
        assert "no parsable file blocks" in transcript.lower()
    finally:
        server.stop()


def test_attempt_reports_skipped_unsafe_paths(tmp_path):
    response = (
        "PLAN: escape attempt\n"
        "```python path=../evil.py\nx=1\n```\n"
        "```python path=good.py\nx=1\n```\n"
    )
    server = FakeOllama([response])
    try:
        cfg = make_cfg(tmp_path, server.url)
        engine = LeanEngine(cfg)
        task = Task(id="1", name="core", description="write lib")
        ok, transcript = engine.attempt(task, failure=None, attempt_no=1)
        assert ok, transcript
        assert (cfg.workspace_abs / "good.py").exists()
        assert "SKIPPED" in transcript and "evil.py" in transcript
        assert not (tmp_path / "evil.py").exists()
    finally:
        server.stop()
