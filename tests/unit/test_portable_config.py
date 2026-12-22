
from videoqa.config import load_config
from videoqa.worker.launcher import WorkerLaunchConfig


def test_worker_paths_follow_config_not_cwd(tmp_path, monkeypatch):
    config = tmp_path / "configs" / "local.yaml"
    config.parent.mkdir()
    config.write_text("""runtime:
  python_env: ../.venv
  data_root: ../data
model:
  path: Qwen/Qwen2.5-VL-7B-Instruct
workers:
  - id: local
    allowed_local_media_path: ../data/videos
  - id: fallback
    model_path: ../models/test
""")
    monkeypatch.chdir(tmp_path.parent)
    cfg = load_config(config)
    first, second = [WorkerLaunchConfig.from_server_config(cfg, w) for w in cfg["workers"]]
    assert first.model_path == "Qwen/Qwen2.5-VL-7B-Instruct"
    assert second.model_path == str(tmp_path / "models/test")
    assert first.python_bin == str(tmp_path / ".venv/bin/python")
    assert first.allowed_local_media_path == second.allowed_local_media_path == str(tmp_path / "data/videos")
