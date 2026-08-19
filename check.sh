#!/usr/bin/env bash
# Definition-of-done gate: run the full test suite + ruff before declaring a change complete.
# Usage: ./check.sh   (run from the repo root)
# Exits non-zero if anything fails, so it can be used as a pre-commit hook or a CI step.
set -euo pipefail

# Use the working venv; `python` is not on PATH in this repo and `venv/` is the wrong venv.
PY="${PYTHON:-.venv/bin/python}"

if [ ! -x "$PY" ]; then
  echo "ERROR: $PY not found. Activate .venv or set PYTHON=<path-to-python>." >&2
  exit 1
fi

echo "==> ruff check ."
"$PY" -m ruff check .
echo
echo "==> pytest"
"$PY" -m pytest
echo
echo "All checks passed."