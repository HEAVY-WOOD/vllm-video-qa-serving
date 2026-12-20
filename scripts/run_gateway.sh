#!/usr/bin/env bash
# Gateway only. This script does not start a vLLM worker.
set -euo pipefail
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"
export PYTHONPATH="$PROJECT_ROOT/src"
export VIDEOQA_CONFIG="${VIDEOQA_CONFIG:-$PROJECT_ROOT/configs/server91.yaml}"
exec "${PYTHON:-/home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python}" -m uvicorn videoqa.api.app:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}"
