from pathlib import Path

from videoqa.config import DEFAULT_CONFIG_PATH, data_root_from_config, load_config


def test_default_config_is_portable_and_writable():
    config = load_config()
    assert DEFAULT_CONFIG_PATH.name == "default.yaml"
    assert config["worker_mode"] == "mock"
    data_root = data_root_from_config(config)
    expected_root = (DEFAULT_CONFIG_PATH.parent / "../data").resolve()
    assert data_root == expected_root
