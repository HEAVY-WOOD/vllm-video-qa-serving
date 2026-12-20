#!/usr/bin/env python3
"""Print a real-worker launch plan without executing it."""

from pathlib import Path
import shlex
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from videoqa.config import load_config
from videoqa.worker.launcher import WorkerLaunchConfig


def main() -> None:
    config_path = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else PROJECT_ROOT / "configs" / "server91.yaml"
    )
    config = load_config(config_path)
    print(f"config={config_path}")
    print(f"worker_mode={config.get('worker_mode', 'mock')}")
    for worker in config.get("workers", []):
        spec = WorkerLaunchConfig.from_server_config(config, worker)
        print(f"\n[{spec.worker_id}]")
        print("endpoint=" + spec.endpoint())
        print("health_path=" + spec.health_path)
        print("request_path=" + spec.request_path)
        print("env=" + repr(spec.environment()))
        print("command=" + shlex.join(spec.command()))


if __name__ == "__main__":
    main()
