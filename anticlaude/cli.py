from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from anticlaude import __version__


def init_logging(root: Path) -> None:
    logs = root / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        handlers=[
            logging.FileHandler(logs / "runner.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
        force=True,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="anticlaude",
        description=(
            "Anticlaude — local-first autonomous coding agent. "
            "Give it a task graph; it plans, edits, verifies, retries and commits, "
            "all on your machine."
        ),
    )
    parser.add_argument("--version", action="version", version=f"Anticlaude {__version__}")
    parser.add_argument("--config", help="Path to a config.yaml (defaults to ./config.yaml).")
    parser.add_argument("--doctor", action="store_true", help="Run environment checks only, then exit.")
    parser.add_argument("--list", dest="list_tasks", action="store_true",
                        help="Print the task graph with current statuses, then exit.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would run (engine, model, order, verify) without doing it.")
    parser.add_argument("--reset", action="store_true",
                        help="Clear runtime progress (state dir only — code and git history stay).")
    parser.add_argument("--task", help="Run only this task id (its dependencies must already be completed).")
    parser.add_argument("--with-deps", action="store_true",
                        help="With --task: also run any of its dependencies that are not completed yet.")
    parser.add_argument("--skip-doctor", action="store_true", help="Skip the environment preflight check.")
    parser.add_argument("--engine", choices=("lean", "aider", "mock"),
                        help="Override the engine from config.yaml.")
    parser.add_argument("--model", help="Override the Ollama model from config.yaml.")
    parser.add_argument("--max-attempts", type=int, help="Override max attempts per task.")
    parser.add_argument("--num-ctx", type=int, help="Override the Ollama context window size.")
    return parser


def resolve_root(config_arg: str | None) -> tuple[Path, Path | None]:
    """Returns (repo root, explicit config file or None).

    The root is where conventions.md, logs/ and the default config.yaml live.
    With --config, the root becomes that file's directory so self-contained
    examples work anywhere.
    """
    if config_arg:
        config_file = Path(config_arg).expanduser().resolve()
        return config_file.parent, config_file
    return Path(__file__).resolve().parent.parent, None


def main(argv: list[str] | None = None) -> int:
    from anticlaude.config import ConfigError, load_config
    from anticlaude.runnerloop import dry_run, list_tasks, reset_state, run

    args = build_parser().parse_args(argv)
    root, config_file = resolve_root(args.config)

    try:
        cfg = load_config(root, config_file=config_file)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 1

    # CLI overrides (win over env vars, which win over config.yaml).
    if args.engine:
        cfg.engine = args.engine
    if args.model:
        cfg.model = args.model
    if args.max_attempts:
        cfg.max_attempts = max(1, args.max_attempts)
    if args.num_ctx:
        cfg.num_ctx = args.num_ctx

    init_logging(cfg.root)
    logger = logging.getLogger("anticlaude")
    logger.info(
        "Anticlaude %s | engine=%s model=%s workspace=%s",
        __version__, cfg.engine, cfg.model, cfg.workspace_abs,
    )

    if args.doctor:
        from anticlaude.doctor import doctor
        return 0 if doctor(cfg) else 1
    if args.list_tasks:
        return list_tasks(cfg)
    if args.dry_run:
        return dry_run(cfg)
    if args.reset:
        return reset_state(cfg)

    return run(cfg, only_task_id=args.task, with_deps=args.with_deps,
               skip_doctor=args.skip_doctor)
