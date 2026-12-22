#!/usr/bin/env bash
# Read-only environment preflight for server 91.
# This script never starts a service, initializes a vLLM engine, loads a model,
# installs packages, writes files, or changes configuration.

set -uo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_FILE="${1:-${PROJECT_ROOT}/configs/server91.yaml}"
FAILURES=0

pass() { printf '[PASS] %s\n' "$1"; }
warn() { printf '[WARN] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1"; FAILURES=$((FAILURES + 1)); }

read_yaml_value() {
  local key="$1"
  awk -v key="$key" '$1 == key ":" {print $2; exit}' "$CONFIG_FILE"
}

printf 'Read-only preflight for 91\n'
printf 'Project root: %s\nConfig: %s\n\n' "$PROJECT_ROOT" "$CONFIG_FILE"

if [[ -r "$CONFIG_FILE" ]]; then pass "config readable"; else fail "config unreadable: $CONFIG_FILE"; exit 1; fi

CONFIG_FILE="$(realpath "$CONFIG_FILE")"
cd "$(dirname "$CONFIG_FILE")" || exit 1
PYTHON_ENV="$(read_yaml_value python_env)"
MODEL_PATH="$(read_yaml_value path)"
DATA_ROOT="$(read_yaml_value data_root)"

[[ -x "$PYTHON_ENV/bin/python" ]] && pass "python environment: $PYTHON_ENV" || fail "python not executable: $PYTHON_ENV/bin/python"
[[ -d "$MODEL_PATH" ]] && pass "model directory exists" || fail "model directory missing: $MODEL_PATH"

for command_name in nvidia-smi ffmpeg ffprobe df free; do
  if command -v "$command_name" >/dev/null 2>&1; then pass "command available: $command_name"; else fail "command missing: $command_name"; fi
done

if command -v nvidia-smi >/dev/null 2>&1; then
  printf '\nGPU summary\n'
  nvidia-smi --query-gpu=index,name,driver_version,memory.total,memory.used,memory.free,compute_cap,pci.bus_id --format=csv,noheader || fail "nvidia-smi query failed"
  printf '\nGPU topology\n'
  nvidia-smi topo -m || fail "nvidia-smi topology query failed"
fi

if [[ -x "$PYTHON_ENV/bin/python" ]]; then
  printf '\nPython package metadata\n'
  "$PYTHON_ENV/bin/python" - "$MODEL_PATH" <<'PY'
import importlib.metadata as metadata
import importlib.util
import pathlib
import sys

model_path = pathlib.Path(sys.argv[1])
print("python:", sys.version.split()[0])
for name in ("torch", "vllm", "transformers", "torchvision", "opencv-python-headless", "torchcodec", "PyNvVideoCodec"):
    try:
        print(f"{name}: {metadata.version(name)}")
    except metadata.PackageNotFoundError:
        print(f"{name}: MISSING")

for module in ("torch", "cv2", "torchcodec", "PyNvVideoCodec"):
    print(f"module {module}:", "FOUND" if importlib.util.find_spec(module) else "MISSING")

try:
    import torch
    print("torch.version.cuda:", torch.version.cuda)
    print("torch.cuda.is_available:", torch.cuda.is_available())
    print("torch.cuda.device_count:", torch.cuda.device_count())
except Exception as exc:
    print("torch runtime check: ERROR", type(exc).__name__, str(exc)[:200])

required = ("config.json", "tokenizer.json")
for filename in required:
    path = model_path / filename
    print(f"model {filename}:", "FOUND" if path.is_file() else "MISSING")

weights = sorted(model_path.glob("*.safetensors"))
print("model safetensors:", len(weights))
print("model index:", "FOUND" if (model_path / "model.safetensors.index.json").is_file() else "MISSING")
print("dangling symlinks:", sum(1 for path in model_path.iterdir() if path.is_symlink() and not path.exists()))
PY
fi

printf '\nVideo tools\n'
if command -v ffmpeg >/dev/null 2>&1; then
  ffmpeg -hide_banner -hwaccels 2>/dev/null | sed 's/^/  /'
  ffmpeg -hide_banner -codecs 2>/dev/null | grep -E '(^| )h264|(^| )hevc|(^| )vp9' | head -n 20 | sed 's/^/  /'
fi

printf '\nStorage\n'
df -h "$PROJECT_ROOT" /dev/shm 2>/dev/null || fail "disk query failed"
free -h 2>/dev/null || fail "memory query failed"

if [[ -d "$DATA_ROOT" ]]; then
  pass "data root exists: $DATA_ROOT"
else
  warn "data root does not exist yet: $DATA_ROOT (not created by preflight)"
fi

printf '\nProcess safety check\n'
MATCHING_PROCESSES="$(ps -eo pid=,args= | awk -v self="$$" '$0 !~ /preflight_91\.sh$/ && $0 ~ /[v]llm|[v]ideoqa/')"
if [[ -n "$MATCHING_PROCESSES" ]]; then
  warn "matching processes already exist; preflight did not start or stop them"
  printf '%s\n' "$MATCHING_PROCESSES"
else
  pass "no matching vllm/videoqa process detected"
fi

if (( FAILURES == 0 )); then
  printf '\nREAD_ONLY_PREFLIGHT_OK\n'
  exit 0
fi

printf '\nREAD_ONLY_PREFLIGHT_FAILED failures=%d\n' "$FAILURES"
exit 1
