"""Small configuration loader for the gateway stage."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "configs" / "default.yaml"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    config_path = Path(path or DEFAULT_CONFIG_PATH).expanduser().resolve()
    if not config_path.is_file():
        raise FileNotFoundError(f"config file does not exist: {config_path}")
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"config root must be a mapping: {config_path}")
    # Explicit file paths are relative to the YAML, independent of launch cwd.
    # Leave bare Hugging Face repository IDs unchanged.
    def localize(section: dict[str, Any], key: str) -> None:
        value = section.get(key)
        if isinstance(value, str) and value.startswith(("./", "../", "~/")):
            section[key] = str((config_path.parent / Path(value).expanduser()).resolve())

    localize(loaded.get("runtime", {}), "python_env")
    localize(loaded.get("model", {}), "path")
    for worker in loaded.get("workers", []):
        for key in ("python_env", "model_path", "allowed_local_media_path"):
            localize(worker, key)
    loaded["_config_path"] = str(config_path)
    return loaded


def data_root_from_config(config: dict[str, Any]) -> Path:
    runtime = config.get("runtime", {})
    data_root = runtime.get("data_root")
    if not data_root:
        raise ValueError("runtime.data_root is required")
    path = Path(data_root).expanduser()
    if not path.is_absolute():
        config_path = config.get("_config_path")
        base = Path(config_path).resolve().parent if config_path else PROJECT_ROOT
        path = base / path
    return path.resolve()
