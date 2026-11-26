from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ENGINES = ("lean", "aider", "mock")


class ConfigError(ValueError):
    """Raised when config.yaml (or CLI overrides) are invalid."""


@dataclass
class Config:
    """Every field has a potato-friendly default: the whole tool must run
    acceptably on a CPU-only laptop with 4 GB of RAM and a slow disk."""

    # Where conventions.md lives (the Anticlaude checkout root).
    root: Path = field(default_factory=Path)

    # Path of the config file this was loaded from (None = pure defaults).
    config_path: Path | None = None

    # --- what runs the tasks ---------------------------------------------
    engine: str = "lean"                     # lean | aider | mock
    model: str = "qwen2.5-coder:1.5b"        # 1.5b fits a 4GB machine; 3b needs ~8GB
    ollama_url: str = "http://127.0.0.1:11434"

    # --- aider-only knobs --------------------------------------------------
    edit_format: str = "whole"

    # --- attempt / retry policy -------------------------------------------
    max_attempts: int = 3
    attempt_timeout_seconds: int = 900       # hard cap for one model attempt
    request_retries: int = 2                 # transient network errors per attempt

    # --- Ollama HTTP knobs (worst-hardware levers) -------------------------
    connect_timeout_seconds: int = 10        # opening the connection
    idle_timeout_seconds: int = 240          # max silence between streamed chunks
    keep_alive: str = "30m"                  # keep weights loaded: slowest thing
    num_ctx: int = 8192                      # context window = the big RAM lever
    temperature: float = 0.2                 # low temp: small models write better code
    num_predict: int | None = None           # cap generated tokens (None = context-limited)

    # --- prompt budgeting ---------------------------------------------------
    context_budget_chars: int = 6000         # repo tree + file contents cap
    per_file_chars: int = 1500               # skip files bigger than this
    failure_tail_chars: int = 3000           # how much of a failure report is fed back

    # --- where things live ---------------------------------------------------
    workspace_dir: Path = Path("workspace/project")
    mock_script_dir: Path | None = None      # engine=mock: directory of canned replies

    # --- verification ---------------------------------------------------------
    test_command: str | None = None
    lint_command: str | None = None
    build_command: str | None = None
    verify_timeout_seconds: int = 600

    @property
    def workspace_abs(self) -> Path:
        if self.workspace_dir.is_absolute():
            return self.workspace_dir
        return self.root / self.workspace_dir

    @property
    def default_verify(self) -> list[str]:
        return [c for c in (self.test_command, self.lint_command, self.build_command) if c]


def _coerce_int(raw: Any, name: str) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"config field '{name}' must be an integer, got {raw!r}") from exc


def load_config(root: Path, config_file: Path | None = None) -> Config:
    """Load config.yaml (optionally a different file, e.g. an example).

    Resolution order per field: environment variable > yaml file > default.
    """
    root = Path(root).resolve()
    raw: dict[str, Any] = {}
    if config_file is not None:
        config_file = Path(config_file)
        if not config_file.exists():
            raise ConfigError(f"Config file not found: {config_file}")
        raw = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ConfigError(f"{config_file} must contain a YAML mapping.")
        config_file = config_file.resolve()
    else:
        default = root / "config.yaml"
        if default.exists():
            raw = yaml.safe_load(default.read_text(encoding="utf-8")) or {}
            config_file = default

    project = raw.get("project") or {}
    if not isinstance(project, dict):
        raise ConfigError("'project' in config.yaml must be a mapping.")

    engine = os.getenv("CODER_ENGINE", raw.get("engine", "lean"))
    if engine not in ENGINES:
        raise ConfigError(
            f"engine '{engine}' is invalid; choose one of: {', '.join(ENGINES)}"
        )

    num_predict_raw = raw.get("num_predict")
    num_predict: int | None = None
    if num_predict_raw is not None:
        num_predict = _coerce_int(num_predict_raw, "num_predict")

    mock_raw = raw.get("mock_script_dir")
    mock_dir: Path | None = None
    if mock_raw:
        mock_dir = Path(str(mock_raw))
        if not mock_dir.is_absolute():
            # Relative mock dirs are resolved against the config file's own
            # directory, so examples stay self-contained.
            base = config_file.parent if config_file else root
            mock_dir = base / mock_dir
        mock_dir = mock_dir.resolve()

    workspace_raw = raw.get("workspace_dir", "workspace/project")

    cfg = Config(
        root=root,
        config_path=config_file,
        engine=engine,
        model=os.getenv("CODER_MODEL", str(raw.get("model", Config.model))),
        ollama_url=os.getenv("OLLAMA_API_BASE", str(raw.get("ollama_url", Config.ollama_url))),
        edit_format=os.getenv("CODER_EDIT_FORMAT", str(raw.get("edit_format", Config.edit_format))),
        max_attempts=_coerce_int(os.getenv("CODER_MAX_ATTEMPTS", raw.get("max_attempts", 3)), "max_attempts"),
        attempt_timeout_seconds=_coerce_int(raw.get("attempt_timeout_seconds", 900), "attempt_timeout_seconds"),
        request_retries=_coerce_int(raw.get("request_retries", 2), "request_retries"),
        connect_timeout_seconds=_coerce_int(raw.get("connect_timeout_seconds", 10), "connect_timeout_seconds"),
        idle_timeout_seconds=_coerce_int(raw.get("idle_timeout_seconds", 240), "idle_timeout_seconds"),
        keep_alive=str(raw.get("keep_alive", "30m")),
        num_ctx=_coerce_int(raw.get("num_ctx", 8192), "num_ctx"),
        temperature=float(raw.get("temperature", 0.2)),
        num_predict=num_predict,
        context_budget_chars=_coerce_int(raw.get("context_budget_chars", 6000), "context_budget_chars"),
        per_file_chars=_coerce_int(raw.get("per_file_chars", 1500), "per_file_chars"),
        failure_tail_chars=_coerce_int(raw.get("failure_tail_chars", 3000), "failure_tail_chars"),
        workspace_dir=Path(str(workspace_raw)),
        mock_script_dir=mock_dir,
        test_command=project.get("test_command"),
        lint_command=project.get("lint_command"),
        build_command=project.get("build_command"),
        verify_timeout_seconds=_coerce_int(project.get("verify_timeout_seconds", 600), "verify_timeout_seconds"),
    )
    if cfg.max_attempts < 1:
        raise ConfigError("max_attempts must be >= 1")
    return cfg
