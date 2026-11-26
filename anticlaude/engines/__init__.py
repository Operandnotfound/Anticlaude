from __future__ import annotations

from anticlaude.config import Config
from anticlaude.engines.base import BaseEngine, EngineError
from anticlaude.engines.aider import AiderEngine, resolve_aider
from anticlaude.engines.lean import LeanEngine
from anticlaude.engines.mock import MockEngine

__all__ = [
    "BaseEngine",
    "EngineError",
    "AiderEngine",
    "LeanEngine",
    "MockEngine",
    "resolve_aider",
    "create_engine",
]


def create_engine(cfg: Config) -> BaseEngine:
    engines = {
        "lean": LeanEngine,
        "aider": AiderEngine,
        "mock": MockEngine,
    }
    factory = engines.get(cfg.engine)
    if factory is None:
        raise EngineError(f"Unknown engine '{cfg.engine}'.")
    return factory(cfg)
