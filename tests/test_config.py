import os

import pytest

from anticlaude.config import Config, ConfigError, load_config


def test_defaults_are_potato_friendly(tmp_path):
    cfg = load_config(tmp_path)
    assert cfg.engine == "lean"
    assert cfg.num_ctx == 8192
    assert cfg.model == "qwen2.5-coder:1.5b"
    assert cfg.max_attempts == 3


def test_yaml_overrides(tmp_path):
    (tmp_path / "config.yaml").write_text(
        "model: qwen2.5-coder:3b\nengine: mock\nnum_ctx: 2048\n"
        "project:\n  test_command: pytest -q\n",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path)
    assert cfg.model == "qwen2.5-coder:3b"
    assert cfg.engine == "mock"
    assert cfg.num_ctx == 2048
    assert cfg.default_verify == ["pytest -q"]


def test_env_overrides_yaml(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text("model: from-yaml\n", encoding="utf-8")
    monkeypatch.setenv("CODER_MODEL", "from-env")
    cfg = load_config(tmp_path)
    assert cfg.model == "from-env"


def test_bad_engine_rejected(tmp_path, monkeypatch):
    monkeypatch.delenv("CODER_ENGINE", raising=False)
    (tmp_path / "config.yaml").write_text("engine: turbo\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(tmp_path)


def test_explicit_config_file(tmp_path):
    other = tmp_path / "sub"
    other.mkdir()
    (other / "config.yaml").write_text(
        "workspace_dir: workspace/example\n", encoding="utf-8"
    )
    cfg = load_config(tmp_path, config_file=other / "config.yaml")
    assert cfg.workspace_abs == tmp_path / "workspace" / "example"


def test_mock_dir_resolves_relative_to_config(tmp_path):
    from anticlaude.engines.mock import default_mock_dir

    other = tmp_path / "examples" / "demo"
    other.mkdir(parents=True)
    (other / "config.yaml").write_text("engine: mock\n", encoding="utf-8")
    cfg = load_config(tmp_path, config_file=other / "config.yaml")
    assert default_mock_dir(cfg) == other / "mock"

    # explicit config beats the convention (relative to the config file's dir)
    (other / "config.yaml").write_text(
        "engine: mock\nmock_script_dir: ../scripts\n", encoding="utf-8"
    )
    cfg = load_config(tmp_path, config_file=other / "config.yaml")
    assert cfg.mock_script_dir == tmp_path / "examples" / "scripts"


def test_non_integer_field_rejected(tmp_path):
    (tmp_path / "config.yaml").write_text("num_ctx: big\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(tmp_path)


def test_workspace_abs_absolute_path(tmp_path):
    cfg = Config(root=tmp_path, workspace_dir=tmp_path / "abs" / "ws")
    assert cfg.workspace_abs == tmp_path / "abs" / "ws"
