from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable

# Ollama streams /api/chat responses as newline-delimited JSON objects. We
# always stream, for two worst-hardware reasons:
#   1. progress is visible while a tiny model grinds token-by-token on CPU,
#   2. the socket timeout then behaves as an *idle* timeout (max silence
#      between chunks) instead of capping the whole generation.


class OllamaError(RuntimeError):
    """Ollama could not fulfil the request (bad model, server error, ...)."""


class OllamaTimeout(OllamaError):
    """Generation stalled or exceeded the attempt deadline."""


def _opts(cfg) -> dict[str, Any]:
    options: dict[str, Any] = {
        "num_ctx": cfg.num_ctx,
        "temperature": cfg.temperature,
    }
    if cfg.num_predict is not None:
        options["num_predict"] = cfg.num_predict
    return options


def chat(
    cfg,
    messages: list[dict[str, str]],
    on_progress: Callable[[int], None] | None = None,
    deadline: float | None = None,
) -> tuple[str, dict[str, Any]]:
    """One streaming chat call. Returns (content, stats).

    Transient network failures are retried cfg.request_retries times; HTTP
    errors from Ollama itself (e.g. unknown model) fail fast — retrying
    those would just burn time on a potato.
    """
    url = cfg.ollama_url.rstrip("/") + "/api/chat"
    payload = {
        "model": cfg.model,
        "messages": messages,
        "stream": True,
        "keep_alive": cfg.keep_alive,
        "options": _opts(cfg),
    }
    data = json.dumps(payload).encode("utf-8")

    last_error: Exception | None = None
    for attempt in range(1, cfg.request_retries + 2):
        try:
            return _chat_once(url, data, cfg, on_progress, deadline)
        except urllib.error.HTTPError as exc:
            raise _http_error(exc) from exc  # Ollama answered: do not retry
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            # Transient transport failure (server restarting, blip on a
            # potato's network stack) — worth one more try.
            last_error = exc
            if attempt <= cfg.request_retries:
                time.sleep(min(2 * attempt, 5))
    raise OllamaError(f"Ollama at {cfg.ollama_url} unreachable after retries: {last_error}")


def _http_error(exc: urllib.error.HTTPError) -> OllamaError:
    try:
        body = exc.read().decode("utf-8", errors="replace")[:500]
    except Exception:  # noqa: BLE001 — best effort only
        body = ""
    try:
        message = json.loads(body).get("error", body)
    except (json.JSONDecodeError, ValueError):
        message = body or str(exc)
    return OllamaError(f"Ollama HTTP {exc.code}: {message}")


def _chat_once(url, data, cfg, on_progress, deadline):
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    started = time.monotonic()
    # Let HTTPError and transport errors propagate raw: HTTPError is converted
    # (and never retried) by chat(); transport errors ARE retried by chat().
    resp = urllib.request.urlopen(request, timeout=cfg.idle_timeout_seconds)

    content_parts: list[str] = []
    stats: dict[str, Any] = {}
    try:
        with resp:
            for raw_line in resp:
                line = raw_line.strip()
                if not line:
                    continue
                if deadline is not None and time.monotonic() > deadline:
                    raise OllamaTimeout(
                        f"Attempt exceeded its deadline after {len(''.join(content_parts))} chars."
                    )
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise OllamaError(f"Ollama sent a non-JSON line: {line[:200]!r}") from exc
                if "error" in event:
                    raise OllamaError(str(event["error"]))
                chunk = event.get("message", {}).get("content", "")
                if chunk:
                    content_parts.append(chunk)
                    if on_progress is not None:
                        on_progress(sum(len(p) for p in content_parts))
                if event.get("done"):
                    stats = {
                        "eval_count": event.get("eval_count"),
                        "eval_duration_ns": event.get("eval_duration"),
                        "total_duration_ns": event.get("total_duration"),
                    }
                    break
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        elapsed = time.monotonic() - started
        raise OllamaTimeout(
            f"Stream stalled after {len(''.join(content_parts))} chars "
            f"(no data for {cfg.idle_timeout_seconds}s; {elapsed:.0f}s elapsed): {exc}"
        ) from exc

    if not content_parts:
        raise OllamaError("Ollama returned an empty response — is the model loaded correctly?")
    return "".join(content_parts), stats


def list_models(cfg) -> list[dict[str, Any]]:
    url = cfg.ollama_url.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        raise OllamaError(f"Could not reach Ollama at {cfg.ollama_url}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise OllamaError(f"Ollama at {cfg.ollama_url} responded with invalid JSON.") from exc
    return list(data.get("models", []))


def check_ollama(cfg) -> tuple[bool, str]:
    """(ok, human message) — reachable, and the configured model is pulled."""
    try:
        models = list_models(cfg)
    except OllamaError as exc:
        return False, f"{exc} Is `ollama serve` running?"
    names = {m.get("name", "") for m in models}
    base = cfg.model.split(":")[0]
    if any(n == cfg.model or n.startswith(base + ":") for n in names):
        size = next(
            (m.get("size") for m in models
             if m.get("name") == cfg.model or m.get("name", "").startswith(base + ":")),
            None,
        )
        human = f"Ollama reachable; model '{cfg.model}' is available."
        if size:
            human += f" ({_human_bytes(size)})"
        return True, human
    available = ", ".join(sorted(names)) or "(none pulled yet)"
    return False, (
        f"Ollama reachable, but '{cfg.model}' is not pulled. "
        f"Run: ollama pull {cfg.model}\nAvailable models: {available}"
    )


def _human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"
