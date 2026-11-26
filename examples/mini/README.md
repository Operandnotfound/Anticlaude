# Mini example — Anticlaude's offline self-test

A deliberately tiny project (stdlib-only todo library + CLI) driven by a
3-task graph. It exists so you can see the entire Anticlaude pipeline work
on any machine, with no model, no Ollama and no network:

```bash
python runner.py --config examples/mini/config.yaml --engine mock
```

What it demonstrates, in order:

1. Task 1 — skeleton + core library, verified with `python3 -m unittest`.
2. Task 2 — **first attempt contains a realistic model bug** (a lenient
   `load_json` that returns an empty list instead of raising
   `FileNotFoundError`). Verification catches it, the failure output is fed
   back, and attempt 2 fixes it. Watch the log for
   `Task 2 attempt 1/3` then `attempt 2/3`.
3. Task 3 — depends on tasks 1 and 2, so it only starts once both pass;
   adds the CLI and a second test module.

Then run it for real with a local model (needs Ollama + `ollama pull
qwen2.5-coder:1.5b`):

```bash
python runner.py --config examples/mini/config.yaml
```

The generated project is written to `workspace/mini` (one git commit per
task). Clear the run to start over:

```bash
python runner.py --config examples/mini/config.yaml --reset
```
