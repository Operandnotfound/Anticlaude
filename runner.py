#!/usr/bin/env python3
"""Anticlaude entrypoint — `python runner.py` still works exactly like before.

The implementation lives in the anticlaude/ package; this shim stays so the
README's original instructions (and everyone's muscle memory) keep working.
"""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

from anticlaude.cli import main  # noqa: E402

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted. State has been preserved. Run runner.py again to resume.")
        sys.exit(130)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("anticlaude").exception("Fatal runner error.")
        sys.exit(1)
