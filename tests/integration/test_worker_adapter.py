import asyncio
import json

import httpx

from videoqa.worker.client import VLLMWorkerClient, build_openai_chat_request
from videoqa.worker.protocol import WorkerGenerateRequest


def test_openai_request_contains_video():
    request = WorkerGenerateRequest(
        request_id="req-1",
        session_id="sess-1",
        turn_id="turn-0001",
        video_path="/tmp/video.mp4",
        question="what happens?",
    )
    payload = build_openai_chat_request(request)
    assert payload["stream"] is False
    assert payload["messages"][0]["content"][0]["type"] == "video_url"


async def _check_client():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        body = json.loads(request.content)
        assert body["model"] == "qwen2.5-vl-7b-instruct"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "adapter answer"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "total_tokens": 12,
                },
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://worker"
    ) as http_client:
        client = VLLMWorkerClient(
            worker_id="worker-0",
            endpoint="http://worker",
            client=http_client,
        )
        health = await client.health_check()
        assert health.status == "ok"
        response = await client.generate(
            WorkerGenerateRequest(
                request_id="req-1",
                session_id="sess-1",
                turn_id="turn-0001",
                video_path="/tmp/video.mp4",
                question="what happens?",
            )
        )
        assert response.text == "adapter answer"
        assert response.usage.total_tokens == 12


def test_client_with_mock_transport():
    asyncio.run(_check_client())
