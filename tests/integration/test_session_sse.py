import json
from pathlib import Path

from fastapi.testclient import TestClient

from videoqa.api.app import create_app


def _config(path: Path, data_root: Path) -> None:
    path.write_text(
        f"""runtime:
  data_root: {data_root}
workers:
  - id: worker-a
    gpu: "none"
    port: 0
  - id: worker-b
    gpu: "none"
    port: 0
""",
        encoding="utf-8",
    )


def _event_data(body: str, event_name: str) -> dict:
    current_event = None
    for line in body.splitlines():
        if line.startswith("event: "):
            current_event = line[7:]
        elif line.startswith("data: ") and current_event == event_name:
            return json.loads(line[6:])
    raise AssertionError(f"missing event {event_name}")


def test_session_affinity_and_sse(tmp_path):
    config = tmp_path / "config.yaml"
    data_root = tmp_path / "data"
    _config(config, data_root)
    video = data_root / "videos" / "vid_test.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"fixture")

    client = TestClient(create_app(config))
    created = client.post(
        "/v1/sessions",
        json={"video_id": "vid_test", "model": "mock-model"},
    )
    assert created.status_code == 201
    session = created.json()

    first = client.post(
        f"/v1/sessions/{session['session_id']}/turns",
        json={"question": "first question"},
    )
    second = client.post(
        f"/v1/sessions/{session['session_id']}/turns",
        json={"question": "second question"},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    first_meta = _event_data(first.text, "meta")
    second_meta = _event_data(second.text, "meta")
    assert first_meta["worker_id"] == session["worker_id"]
    assert second_meta["worker_id"] == session["worker_id"]
    assert _event_data(first.text, "done")["turn_id"] == "turn_0001"
    assert _event_data(second.text, "done")["turn_id"] == "turn_0002"
    assert "event: metrics" in first.text
    assert "event: token" in first.text
