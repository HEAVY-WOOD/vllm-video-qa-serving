#!/usr/bin/env bash
set -euo pipefail
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"
export PYTHONPATH="$PROJECT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
PYTHON_BIN="${PYTHON:-python3}"

printf 'Running stage-11 regression suite with %s\n' "$PYTHON_BIN"
"$PYTHON_BIN" -m unittest discover \
  -s "$PROJECT_ROOT/tests/regression" \
  -p 'test_*.py' \
  -v

if "$PYTHON_BIN" -m pytest --version >/dev/null 2>&1; then
  printf '\npytest is available, running the legacy test tree as well\n'
  "$PYTHON_BIN" -m pytest -q "$PROJECT_ROOT/tests"
else
  printf '\npytest is not installed, skipped legacy pytest-function tests\n'
fi
