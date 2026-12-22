#!/usr/bin/env bash
# Gateway only. This script does not start a vLLM worker.
set -euo pipefail
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"
export PYTHONPATH="$PROJECT_ROOT/src"
export VIDEOQA_CONFIG="${VIDEOQA_CONFIG:-$PROJECT_ROOT/configs/default.yaml}"
if [[ -z "${PYTHON:-}" && ! -x "$PROJECT_ROOT/.venv/bin/python" ]]; then PYTHON=python3; fi
exec "${PYTHON:-$PROJECT_ROOT/.venv/bin/python}" -m uvicorn videoqa.api.app:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
