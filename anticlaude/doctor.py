"""Preflight checks. The point is to catch setup problems BEFORE burning
hours of potato-CPU time on attempts that were never going to work."""
from __future__ import annotations

import logging
import os
import platform
import shutil
import sys
from pathlib import Path

logger = logging.getLogger("anticlaude")

WIDTH = 62


def _check(ok: bool, label: str, detail: str = "") -> bool:
    mark = "OK  " if ok else "FAIL"
    line = f"[{mark}] {label}"
    if detail:
        line += f": {detail}"
    print(line)
    return ok


def _warn(label: str, detail: str = "") -> None:
    line = f"[WARN] {label}"
    if detail:
        line += f": {detail}"
    print(line)


def total_ram_bytes() -> int | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        pass
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    if sys.platform == "win32":  # pragma: no cover — Windows only
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return int(stat.ullTotalPhys)
        except Exception:  # noqa: BLE001
            return None
    return None


def available_ram_bytes() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def hardware_summary() -> str:
    cpus = os.cpu_count() or 1
    total = total_ram_bytes()
    avail = available_ram_bytes()
    ram = f"{_human(total)} total" if total else "RAM unknown"
    if avail:
        ram += f" / {_human(avail)} available"
    return f"{cpus} vCPU, {ram}, {platform.machine()}"


def doctor(cfg) -> bool:
    from anticlaude import ollama
    from anticlaude.engines import resolve_aider
    from anticlaude.engines.mock import default_mock_dir

    print("=" * WIDTH)
    print(f"ANTICLAUDE — ENVIRONMENT CHECK (engine: {cfg.engine})")
    print("=" * WIDTH)

    all_ok = True

    ok = sys.version_info >= (3, 10)
    _check(ok, f"python {sys.version.split()[0]} (need 3.10+)")
    all_ok &= ok

    git_path = shutil.which("git")
    all_ok &= _check(bool(git_path), "git on PATH", git_path or "not found — install git")

    workspace = cfg.workspace_abs
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        probe = workspace / ".write_test"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        ok = True
    except OSError as exc:
        ok = False
        logger.debug("workspace probe failed", exc_info=exc)
    all_ok &= _check(ok, "workspace writable", str(workspace))

    try:
        free = shutil.disk_usage(workspace).free
        ok = free > 200 * 1024 * 1024
        all_ok &= _check(ok, "disk free", _human(free) + (" (need >200 MB)" if not ok else ""))
    except OSError as exc:
        all_ok &= _check(False, "disk free", str(exc))

    print(f"[INFO] hardware: {hardware_summary()}")

    if cfg.engine == "aider":
        aider_path = resolve_aider()
        ok = aider_path is not None
        all_ok &= _check(ok, "aider on PATH", aider_path or "not found — pip install aider-chat, or switch to --engine lean")
        if aider_path:
            from anticlaude.shell import run_command
            ok, output = run_command(f'"{aider_path}" --version', cwd=cfg.root, timeout=60)
            _check(ok, "aider --version", output.strip().splitlines()[0] if output.strip() else "(no output)")
            all_ok &= ok

    if cfg.engine == "lean":
        ok, msg = ollama.check_ollama(cfg)
        all_ok &= _check(ok, msg.splitlines()[0])
        if ok:
            models = ollama.list_models(cfg)
            base = cfg.model.split(":")[0]
            size = next((m.get("size") for m in models
                         if m.get("name") == cfg.model or m.get("name", "").startswith(base + ":")), None)
            avail = available_ram_bytes()
            if size and avail and size > avail * 0.85:
                _warn(
                    f"model {_human(size)} vs {_human(avail)} available RAM",
                    "the model may swap or OOM — consider a smaller quant "
                    "(e.g. qwen2.5-coder:1.5b) or a lower num_ctx",
                )
            else:
                _check(True, "model fits in available RAM")

    if cfg.engine == "mock":
        mock_dir = default_mock_dir(cfg)
        all_ok &= _check(mock_dir.is_dir(), "mock script dir", str(mock_dir))

    # Verification tools: warnings only, because commands may live in a venv
    # the doctor can't see.
    for command in cfg.default_verify:
        binary = command.split()[0]
        if binary in {"python", "python3"}:
            continue
        if shutil.which(binary) is None:
            _warn(f"'{binary}' not on PATH", f"verify command '{command}' may fail")

    if not cfg.default_verify:
        _warn("no verify commands configured",
              "completed tasks can only be trusted blindly — set project.test_command")

    print("=" * WIDTH)
    print("All checks passed." if all_ok else "Fix the FAIL items above before running tasks.")
    print("=" * WIDTH)
    return all_ok
