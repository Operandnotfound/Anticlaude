from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# Local models are unreliable writers: they half-open fences, invent absolute
# paths, or use ```filename as the fence info string. The parser below
# accepts the formats small models actually produce:
#
#   ```python path=app/main.py          (preferred — taught in the prompt)
#   ```path=app/main.py
#   ```app/main.py                      (path used as the "language")
#   ```python app/main.py
#
# Anything else is prose and is ignored. A first line inside the fence of the
# form `# file: app/main.py` is honoured as a last resort.

_FENCE_RE = re.compile(
    r"^[ \t]*```([^\n]*)\n(.*?)(?=^[ \t]*```|\Z)", re.MULTILINE | re.DOTALL
)
_INFO_PATH_RE = re.compile(r"(?:path|file)\s*[:=]\s*([^\s`]+)", re.IGNORECASE)
_INNER_PATH_RE = re.compile(
    r"^\s*(?:#|//|<!--)?\s*(?:file|path)\s*[:=]\s*([\w./\\-]+)", re.IGNORECASE
)
_BARE_PATH_RE = re.compile(r"^[\w./\\][\w./\\-]*$")

_BINEY_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".woff", ".woff2",
    ".ttf", ".pdf", ".zip", ".gz", ".tar", ".so", ".dylib", ".dll", ".exe",
    ".class", ".pyc", ".bin", ".sqlite3", ".db",
)


@dataclass
class FileBlock:
    path: str
    content: str
    lang: str = ""


def sanitize_rel_path(raw: str) -> str | None:
    """Normalize a model-supplied path, or return None if it is unsafe.

    Rejects absolute paths, drive letters, URLs, any '..' traversal, and
    empty results. Survives backslashes, quoting and './' prefixes.
    """
    raw = raw.strip().strip("\"'`").replace("\\", "/")
    if not raw or raw.endswith("/"):
        return None
    if raw.startswith("/") or "://" in raw or re.match(r"^[A-Za-z]:", raw):
        return None
    parts = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _path_from_info(info: str) -> str | None:
    """Return the raw path token when the info string looks like it names a
    file, even if sanitize_rel_path rejects it. Keeping the raw string lets
    apply_file_blocks report exactly what was skipped and why; nothing
    unsafe is ever written."""
    match = _INFO_PATH_RE.search(info)
    token = match.group(1) if match else None
    if token is None:
        tokens = info.split()
        if tokens:
            last = tokens[-1]
            if _BARE_PATH_RE.match(last) and ("/" in last or "." in Path(last).suffix):
                # ```app/main.py  or  ```python app/main.py — but plain ```python
                # or ```text is a language tag, not a path.
                if "." in last and not last.startswith("."):
                    token = last
    if token is None:
        return None
    # Normalized when safe; raw token kept when unsafe so downstream code can
    # report exactly what was rejected.
    return sanitize_rel_path(token) or token


def parse_file_blocks(text: str) -> list[FileBlock]:
    blocks: list[FileBlock] = []
    seen: dict[str, int] = {}
    for match in _FENCE_RE.finditer(text):
        info, body = match.group(1).strip(), match.group(2)
        path = _path_from_info(info)
        lang = ""
        if info:
            first_token = info.split()[0]
            if first_token.isalpha() and not first_token.endswith(".py"):
                lang = first_token.lower()
        if path is None:
            inner = _INNER_PATH_RE.search(body.lstrip()[:120])
            if inner:
                path = sanitize_rel_path(inner.group(1)) or inner.group(1)
        if path is None:
            continue
        content = body
        if content.endswith("\n"):
            content = content[:-1]
        if path in seen:
            blocks[seen[path]] = FileBlock(path=path, content=content, lang=lang)
        else:
            seen[path] = len(blocks)
            blocks.append(FileBlock(path=path, content=content, lang=lang))
    return blocks


def apply_file_blocks(workspace: Path, blocks: list[FileBlock]) -> tuple[list[str], list[str]]:
    """Write blocks inside the workspace. Returns (written, skipped).

    Every path is re-validated against the resolved workspace root, so even
    a malicious or confused model cannot escape the project directory.
    """
    workspace = workspace.resolve()
    written: list[str] = []
    skipped: list[str] = []
    for block in blocks:
        rel = sanitize_rel_path(block.path)
        if rel is None:
            skipped.append(f"{block.path} (unsafe or unusable path)")
            continue
        if Path(rel).suffix.lower() in _BINEY_SUFFIXES:
            skipped.append(f"{rel} (looks binary)")
            continue
        target = (workspace / rel).resolve()
        if workspace != target and workspace not in target.parents:
            skipped.append(f"{rel} (escapes the workspace)")
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(block.content, encoding="utf-8", errors="strict")
            tmp.replace(target)
        except (OSError, UnicodeError) as exc:
            skipped.append(f"{rel} (write failed: {exc})")
            continue
        written.append(rel)
    return written, skipped
