from pathlib import Path

from fastapi.testclient import TestClient

from videoqa.api.app import create_app
from videoqa.video.probe import VideoMetadata


def _write_config(path: Path, data_root: Path) -> None:
    path.write_text(
        f"""runtime:
  data_root: {data_root}
gateway:
  max_video_size_mb: 1
  max_video_duration_s: 10
""",
        encoding="utf-8",
    )


def test_health_and_readiness(tmp_path):
    config = tmp_path / "config.yaml"
    _write_config(config, tmp_path / "data")
    client = TestClient(create_app(config))

    health = client.get("/healthz")
    ready = client.get("/readyz")

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert ready.status_code == 200
    assert "ready_workers=mock-worker-0" in ready.json()["detail"]


def test_upload_persists_metadata(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    _write_config(config, tmp_path / "data")

    def fake_probe(path):
        assert Path(path).is_file()
        return VideoMetadata(
            duration_ms=1200,
            width=320,
            height=240,
            fps=25.0,
            codec="h264",
        )

    monkeypatch.setattr("videoqa.video.storage.probe_video", fake_probe)
    client = TestClient(create_app(config))

    response = client.post(
        "/v1/videos",
        files={"file": ("clip.mp4", b"fake-video", "video/mp4")},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "ready"
    assert body["width"] == 320
    assert body["duration_ms"] == 1200
    assert Path(body["path"]).is_file()
