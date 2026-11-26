<div align="center">

# ANTICLAUDE

### Your code. Your machine. Your model.

**A local-first autonomous coding agent for Ollama and open-weight models — built to run on the worst hardware you can find.**

Give it a task graph.
It understands your codebase, plans the work, writes code, runs your tests, reads the failures, fixes itself, and commits — entirely on your machine.

<br/>

[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white)](#)
[![Ollama](https://img.shields.io/badge/Powered%20by-Ollama-000000?style=for-the-badge)](#)
[![Local](https://img.shields.io/badge/100%25-Local-00C853?style=for-the-badge)](#)
[![No aider required](https://img.shields.io/badge/Batteries--included-lean%20engine-white?style=for-the-badge)](#)

<br/>

> ## Stop renting intelligence for tasks your own machine can run.

</div>

---

## What is Anticlaude?

**Anticlaude is a local autonomous coding agent.** Instead of sending your source code to a cloud API, it uses **Ollama and locally running open-weight models** to implement a task graph inside your project, verifying every step with commands you choose.

You give it a goal broken into tasks. Anticlaude does the rest:

```text
YOUR TASKS (tasks.yaml)
     │
     ▼
PICK THE NEXT READY TASK (respects depends_on)
     │
     ▼
BUILD A PROMPT (repo tree + small files + conventions + memory + failures)
     │
     ▼
LOCAL MODEL WRITES COMPLETE FILES
     │
     ▼
RUN VERIFY COMMANDS (pytest / ruff / build — the source of truth)
     │
   pass ──► GIT COMMIT (one commit per task)
     │
   fail ──► FEED THE ERROR BACK ──► TRY AGAIN
     │
     ▼
DONE / BLOCKED (with full artifacts for diagnosis)
```

Verification results are the source of truth, never the model's confidence.

---

## What's new in v3 — built for the worst hardware possible

| | v2 | v3 |
|---|---|---|
| Code-writing backend | aider-chat only (~100 deps) | **3 engines**: `lean` (built-in, zero extra deps), `aider` (optional), `mock` (offline) |
| Minimum install | Python + PyYAML + aider-chat + Ollama | **Python + PyYAML** (lean engine) |
| Ollama tuning | none | streaming with idle timeouts, retries, `num_ctx`, `keep_alive`, temperature, token caps |
| RAM awareness | none | doctor reports RAM/CPU/disk and warns when the model won't fit |
| Prompt size | unbounded | **budgeted context**: repo tree + small files only, failure paths prioritized |
| Self-test without a model | impossible | `--engine mock` runs the whole pipeline offline |
| Single task | crashed with `KeyError` | clean dependency checks + `--with-deps` |
| Project memory | committed into your project | kept outside the workspace, auto-trimmed |
| Diagnosing failures | read a giant log | per-attempt prompt/response/verify artifacts on disk |
| Own test suite | none | 53 tests, including full end-to-end pipeline runs |

**The lean engine** is the headline: a complete coding agent in the standard library. It streams from Ollama's `/api/chat`, teaches small models a strict whole-file output format, parses and safely applies fenced file blocks (path traversal is rejected), and never trusts the model's opinion — only your verify commands.

---

## Try it in 30 seconds — no model, no GPU, no network

The repo ships a scripted "model" so you can watch the entire loop work on literally any machine that runs Python:

```bash
pip install pyyaml
python runner.py --engine mock
```

You'll see all 6 tasks of the demo SMS-CRM project get implemented, tested (`pytest -q`), linted (`ruff check .`), and committed one commit per task into `workspace/sms-crm/`.

A second, self-contained example proves **self-correction**: task 2's first scripted attempt has a bug, verification catches it, the failure output is fed back, and attempt 2 fixes it:

```bash
python runner.py --config examples/mini/config.yaml --engine mock
```

---

## Requirements

- Python 3.10+
- PyYAML (`pip install -r requirements.txt`)
- For the `lean` engine: [Ollama](https://ollama.com) + a pulled model
- For the `aider` engine: `pip install aider-chat` (optional)
- For verifying the demo project: `pip install fastapi uvicorn sqlalchemy pyjwt bcrypt httpx pytest ruff`

## Quick start with a real local model

```bash
# 1. install Ollama and pull a small coder model
ollama pull qwen2.5-coder:1.5b     # fits 4 GB machines
# ollama pull qwen2.5-coder:3b    # better, needs ~8 GB free

# 2. run Anticlaude
python runner.py
```

The doctor runs first and checks Python, git, disk, RAM, Ollama reachability, the model, and whether your verify tools are installed — before a single attempt is wasted.

## Model choices by hardware

| Machine | Model | `num_ctx` | Notes |
|---|---|---|---|
| 4 GB RAM, CPU-only | `qwen2.5-coder:1.5b` (or `:0.5b`) | 4096 | set `context_budget_chars: 4000` |
| 8 GB RAM | `qwen2.5-coder:3b` | 8192 | the sweet spot |
| 16 GB+ / any GPU | `qwen2.5-coder:7b` | 16384 | strongest reasoning |

Extra levers for weak machines:

- `keep_alive: "30m"` — never reload weights from disk between tasks (the single biggest speed win on slow disks).
- `OLLAMA_MAX_LOADED_MODELS=1` and `OLLAMA_NUM_PARALLEL=1` when serving Ollama yourself.
- Lower `num_ctx` first, then `context_budget_chars` — the KV cache is what eats RAM.

## How the lean engine talks to small models

Local 0.5b–3b models are bad at unified diffs and tool calls but good at rewriting whole files. So the contract is strict and parsed defensively:

1. The prompt contains the **repo tree**, inlined contents of small files (files named in failure reports get priority), your conventions, recent memory, and the task.
2. The model must answer with a short `PLAN:` and complete fenced blocks: ```` ```python path=app/main.py ````.
3. Blocks are parsed leniently (several formats small models actually produce) and applied **atomically and safely** — absolute paths, `..` traversal, symlink escapes and binary guesses are refused and reported.
4. Your verify commands decide the outcome. Failures are fed back verbatim for the next attempt.

## CLI reference

```text
python runner.py                     # run all tasks (resume-aware)
python runner.py --doctor            # environment checks only
python runner.py --list              # task graph + statuses + attempts
python runner.py --dry-run           # what would run: engine, model, order, verify
python runner.py --task 4            # run one task (deps must be completed)
python runner.py --task 4 --with-deps  # include its unfinished dependencies
python runner.py --reset             # clear progress (code/git stay)
python runner.py --engine mock       # offline scripted run / self-test
python runner.py --config examples/mini/config.yaml   # another project
```

Overrides: `--model`, `--engine`, `--max-attempts`, `--num-ctx` (each also has an env var: `CODER_MODEL`, `CODER_ENGINE`, `CODER_MAX_ATTEMPTS`, `OLLAMA_API_BASE`).

## Where things live

```text
config.yaml            the knobs (every one is documented inline)
tasks.yaml             the task graph — the source of truth for WHAT to build
conventions.md         injected into every prompt
mock/                  scripted responses for --engine mock
workspace/<project>/   the generated project (its own git repo)
workspace/_runner_state_<project>/
    tasks.json         runtime progress (resume support)
    run_state.json     run summary
    MEMORY.md          rolling project memory (bounded, outside the project!)
    attempts/task_N/   per-attempt prompt / response / verify output
logs/runner.log        full log trail
```

## The task graph

```yaml
tasks:
  - id: "4"
    name: Campaign API
    depends_on: ["3"]
    verify:                 # run in workspace_dir; decides pass/fail
      - pytest -q
    description: >
      Be explicit — small local models plan poorly.
```

- `depends_on` forms a DAG (cycles are rejected at load).
- `verify` falls back to `project.test_command` / `lint_command` / `build_command`.
- Re-runs resume: completed tasks are never redone, blocked ones stay put.

## The Philosophy

Modern coding agents are powerful, but many require cloud access, API keys, subscriptions, usage limits, and sending your code to external infrastructure. Anticlaude explores a different direction: **one local system** — your computer, your models, your code, your environment, your terminal.

The loop is deliberately boring and verifiable: Analyze → Plan → Execute → **Verify** → Debug → Repeat. A tiny model that writes a file that fails `pytest` has failed, whatever it claims; the same file that passes your suite has succeeded.

## Privacy

Your code stays on your machine. No API calls, no telemetry, no cloud dependency. `--engine mock` works with the network cable pulled out.

## Comparison

| Feature | Cloud Coding Agents | Anticlaude |
|---|---|---|
| Runs locally | Usually no | Yes |
| Works on CPU-only laptops | No | Yes (lean engine, 1.5b) |
| Requires API key | Often | No |
| Subscription required | Often | No |
| Your code leaves your machine | Often | Not required |
| Bring your own model | Limited | Yes |
| Verifiable offline self-test | No | `--engine mock` |

## Development

```bash
pip install pyyaml pytest
python -m pytest tests/ -q
```

The suite covers the file-block parser (including path-traversal attacks), config, task-graph validation (cycles, duplicates), the streaming Ollama client (against a fake server), and full end-to-end pipeline runs via the mock engine.

## Roadmap

**Done in v3**

- Lean engine (zero-dependency local agent)
- Streaming with idle timeouts, retries, keep-alive
- Hardware-aware doctor (RAM/disk/model-fit advisories)
- Budgeted context building with failure-path priority
- Mock engine + offline self-test examples
- Per-attempt artifact capture
- Per-workspace state, resume, `--task`, `--with-deps`, `--reset`, `--list`, `--dry-run`
- Aider kept as an optional engine (`--no-auto-commits` — the runner owns git)

**Next**

- Multi-agent workflows
- Persistent cross-run semantic memory
- Parallel task execution (when RAM allows)
- Sandboxed command execution
- Model benchmarking across the task graph

## Why "Anticlaude"?

Because powerful coding agents should not require renting intelligence from the cloud. It is not about attacking any particular product — it's about the alternative: powerful coding agents running locally, using models you control, on hardware you own.

<div align="center">

ANTICLAUDE — YOUR CODE. YOUR MACHINE. YOUR MODEL.

⭐ If you find Anticlaude interesting, consider giving the project a star.

</div>
