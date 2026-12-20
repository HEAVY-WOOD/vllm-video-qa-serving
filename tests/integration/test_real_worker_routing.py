import asyncio
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from videoqa.api.app import create_app
from videoqa.worker.client import VLLMWorkerClient


def test_real_mode_session_route_with_mock_transport(tmp_path):
    config = tmp_path / "config.yaml"
    data_root = tmp_path / "data"
    config.write_text(
        f"""runtime:
  python_env: /home/yaofuming/DEV/learn-agent-cache-routing/.venv
  data_root: {data_root}
worker_mode: real
model:
  name: qwen2.5-vl-7b-instruct
  path: /tmp/model
workers:
  - id: real-worker-0
    gpu: "0"
    host: worker
    port: 8101
    health_path: /health
    request_path: /v1/chat/completions
""",
        encoding="utf-8",
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/metrics":
            return httpx.Response(
                200,
                text=(
                    "vllm:prefix_cache_queries_total 0\n"
                    "vllm:prefix_cache_hits_total 0\n"
                    "vllm:mm_cache_queries_total 0\n"
                    "vllm:mm_cache_hits_total 0\n"
                ),
            )
        body = json.loads(request.content)
        assert body["model"] == "qwen2.5-vl-7b-instruct"
        if body.get("stream"):
            return httpx.Response(
                200,
                text=(
                    'data: {"choices":[{"delta":{"content":"real worker result"}}]}\n'
                    'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                    '"usage":{"prompt_tokens":1,"completion_tokens":3,"total_tokens":4}}\n'
                    'data: [DONE]\n'
                ),
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "real worker result"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
            },
        )

    async_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://worker",
    )

    def factory(spec):
        return VLLMWorkerClient(
            worker_id=spec.worker_id,
            endpoint=spec.endpoint(),
            health_path=spec.health_path,
            request_path=spec.request_path,
            client=async_client,
        )

    app = create_app(config, worker_client_factory=factory)
    video = app.state.video_storage.root / "vid_real.mp4"
    video.write_bytes(b"fixture")
    client = TestClient(app)

    assert client.get("/readyz").status_code == 200
    created = client.post(
        "/v1/sessions",
        json={"video_id": "vid_real", "model": "qwen2.5-vl-7b-instruct"},
    )
    turn = client.post(
        f"/v1/sessions/{created.json()['session_id']}/turns",
        json={"question": "what happens?"},
    )
    assert created.status_code == 201
    assert turn.status_code == 200
    assert "real worker result" in turn.text

    asyncio.run(async_client.aclose())
