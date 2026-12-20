import asyncio
import json

import httpx

from videoqa.worker.client import VLLMWorkerClient
from videoqa.worker.protocol import WorkerGenerateRequest


def test_stream_request_and_parser():
    async def check():
        seen = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            body = "\n".join(
                [
                    'data: {"choices":[{"delta":{"content":"hello"}}]}',
                    'data: {"choices":[{"delta":{"content":" world"},"finish_reason":"stop"}]}',
                    'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}',
                    "data: [DONE]",
                    "",
                ]
            )
            return httpx.Response(200, text=body)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="http://worker",
        ) as http_client:
            client = VLLMWorkerClient(
                worker_id="worker-0",
                endpoint="http://worker",
                client=http_client,
            )
            chunks = []
            usage = None
            async for chunk in client.stream_generate(
                WorkerGenerateRequest(
                    request_id="r",
                    session_id="s",
                    turn_id="t",
                    video_path="/tmp/v.mp4",
                    question="q",
                    stream=True,
                )
            ):
                chunks.append(chunk.text)
                usage = chunk.usage or usage

            assert seen["stream"] is True
            assert seen["stream_options"]["include_usage"] is True
            assert "".join(chunks) == "hello world"
            assert usage is not None
            assert usage.total_tokens == 5

    asyncio.run(check())
