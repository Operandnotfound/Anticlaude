# Local Coder — v2

## What was actually wrong with v1

From your `logs/runner.log`, every attempt failed in ~250-300ms — far too
fast for a real model call, and identical on all 5 retries. Three things in
the old code explain that:

1. **`run_aider()` never passed `--model` to Aider** — it only set an
   `AIDER_MODEL` environment variable and hoped Aider picked it up in
   single-shot (`--message`) mode. If it didn't, Aider falls back to its
   default model, which needs a cloud API key you don't have — an
   instant, silent failure. This is the most likely cause of what you saw.
2. **The failure reason was never logged.** When a task finally got marked
   `blocked`, the actual Aider error was captured into a variable and then
   discarded — never written to the log or anywhere else. So even the
   correct diagnosis was invisible to you.
3. **`config.yaml` and `tasks.yaml` were both dead files.** `runner.py`
   never parsed YAML at all — it only read `workspace/tasks.json` (which
   defaults to one placeholder "Example task"), so your actual 6-task SMS
   CRM plan in `tasks.yaml` was never executed by the runner. That's also
   why your `.aider.chat.history.md` shows you working with Aider by hand
   afterward — the automation and your real work had become disconnected.

## What v2 fixes

- Passes `--model ollama/<model>` explicitly instead of relying on an env
  var quirk.
- Never swallows a failure: full Aider/verify output is always logged to
  `logs/runner.log` and appended to `<workspace>/MEMORY.md`.
- Actually reads `config.yaml` and `tasks.yaml` — they're the real config
  and task graph now, not decoration.
- `python runner.py --doctor` checks git, Aider, and Ollama (and whether
  the configured model is actually pulled) *before* burning attempts — so
  a broken setup fails once with a clear message instead of retrying
  blindly.
- Aider now runs inside `workspace/sms-crm` with its own isolated git
  repo, instead of at the tool's own root, so generated project code
  never mixes with the runner's own files.
- Lower default `max_attempts` (3) and a shorter per-attempt timeout
  (15 min instead of 60), since a small local model that's going to fail
  a task usually fails it the same way every time — no point burning an
  hour finding that out on a laptop that's already struggling.
- Default model is `qwen2.5-coder:3b`, not `7b` — noticeably faster and
  lighter on a CPU-only, 16GB machine. `edit_format: whole` is set in
  `config.yaml` because small local models are much more reliable
  producing whole-file rewrites than valid diffs; bump to `7b` and/or
  `diff` later if 3b's output quality isn't good enough.

## Running it

```bash
pip install -r requirements.txt
ollama pull qwen2.5-coder:3b        # or whichever model you set in config.yaml
python runner.py --doctor           # confirm the setup is actually sane
python runner.py                    # run the full task graph in tasks.yaml
python runner.py --task 3           # run just one task (deps must already be done)
```

Progress lives in `workspace/_runner_state/`, the generated project in
`workspace/sms-crm/` (its own git history), and a running human-readable
log of what was done and why in `workspace/sms-crm/MEMORY.md` — the memory
file you'd asked Aider to maintain by hand is now built into the runner
itself instead of depending on the model to remember to update it.

Edit `tasks.yaml` to change what gets built, and `config.yaml` to change
the model, timeouts, or verification commands — both are now the actual
source of truth.
