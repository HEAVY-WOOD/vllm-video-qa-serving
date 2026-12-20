from pathlib import Path

from videoqa.config import DEFAULT_CONFIG_PATH, data_root_from_config, load_config


def test_default_config_is_portable_and_writable():
    config = load_config()
    assert DEFAULT_CONFIG_PATH.name == "default.yaml"
    data_root = data_root_from_config(config)
    assert data_root == Path(__file__).resolve().parents[2] / "data"
    assert "/home/yaofuming" not in str(data_root)
