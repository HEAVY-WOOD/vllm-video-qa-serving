"""HTTP adapter for a vLLM OpenAI-compatible worker."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx

from videoqa.worker.protocol import (
    WorkerGenerateRequest,
    WorkerGenerationResponse,
    WorkerHealthResponse,
    WorkerUsage,
)


def build_openai_chat_request(request: WorkerGenerateRequest) -> dict[str, Any]:
    messages: list[dict[str, Any]] = [
        {"role": message.role, "content": message.content}
        for message in request.history
    ]
    user_content: list[dict[str, Any]] = [
        {"type": "text", "text": request.question}
    ]
    if request.include_video:
        user_content.insert(
            0,
            {
                "type": "video_url",
                "video_url": {"url": f"file://{request.video_path}"},
            },
        )
    messages.append({"role": "user", "content": user_content})
    payload: dict[str, Any] = {
        "model": request.model,
        "messages": messages,
        "max_tokens": request.max_tokens,
        "temperature": request.temperature,
        "stream": request.stream,
    }
    if request.stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _message_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        text_parts = [
            item.get("text", "")
            for item in value
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        return "".join(text_parts)
    return str(value)


@dataclass(frozen=True)
class WorkerStreamChunk:
    text: str = ""
    finish_reason: str | None = None
    usage: WorkerUsage | None = None


def _parse_usage(payload: dict[str, Any]) -> WorkerUsage | None:
    raw = payload.get("usage")
    if not isinstance(raw, dict):
        return None
    prompt_tokens = raw.get("prompt_tokens")
    completion_tokens = raw.get("completion_tokens")
    total_tokens = raw.get("total_tokens")
    if (
        completion_tokens is None
        and prompt_tokens is not None
        and total_tokens is not None
    ):
        completion_tokens = max(0, total_tokens - prompt_tokens)
    return WorkerUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


class VLLMWorkerClient:
    def __init__(
        self,
        *,
        worker_id: str,
        endpoint: str,
        health_path: str = "/health",
        timeout_seconds: float = 120.0,
        request_path: str = "/v1/chat/completions",
        metrics_path: str = "/metrics",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.worker_id = worker_id
        self.endpoint = endpoint.rstrip("/")
        self.health_path = health_path
        self.request_path = request_path
        self.metrics_path = metrics_path
        self._client = client or httpx.AsyncClient(
            base_url=self.endpoint,
            timeout=timeout_seconds,
        )
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def health_check(self) -> WorkerHealthResponse:
        try:
            response = await self._client.get(self.health_path)
        except httpx.HTTPError as exc:
            return WorkerHealthResponse(
                worker_id=self.worker_id,
                status="unavailable",
                detail=f"{type(exc).__name__}: {exc}",
            )
        if not 200 <= response.status_code < 300:
            return WorkerHealthResponse(
                worker_id=self.worker_id,
                status="unavailable",
                detail=f"http_status={response.status_code}",
            )
        model_loaded = None
        try:
            health_payload = response.json()
            if isinstance(health_payload, dict):
                value = health_payload.get("model_loaded")
                model_loaded = value if isinstance(value, bool) else None
        except ValueError:
            pass
        return WorkerHealthResponse(
            worker_id=self.worker_id,
            status="ok",
            detail="health endpoint responded",
            model_loaded=model_loaded,
        )

    async def metrics_snapshot(self) -> dict[str, float]:
        """Return summed numeric samples for selected vLLM counters."""
        try:
            response = await self._client.get(self.metrics_path)
            response.raise_for_status()
        except httpx.HTTPError:
            return {}

        wanted = {
            "vllm:prefix_cache_queries_total",
            "vllm:prefix_cache_hits_total",
            "vllm:prompt_tokens_cached_total",
            "vllm:mm_cache_queries_total",
            "vllm:mm_cache_hits_total",
        }
        values = {name: 0.0 for name in wanted}
        for line in response.text.splitlines():
            if not line or line.startswith("#") or " " not in line:
                continue
            metric, raw_value = line.split(None, 1)
            name = metric.split("{", 1)[0]
            if name not in wanted:
                continue
            try:
                values[name] += float(raw_value.strip())
            except ValueError:
                continue
        return values

    async def generate(
        self, request: WorkerGenerateRequest
    ) -> WorkerGenerationResponse:
        response = await self._client.post(
            self.request_path,
            json=build_openai_chat_request(request),
        )
        response.raise_for_status()
        payload = response.json()
        choices = payload.get("choices") or []
        if not choices:
            raise RuntimeError("worker response has no choices")
        choice = choices[0]
        message = choice.get("message") or {}
        usage = _parse_usage(payload) or WorkerUsage()
        return WorkerGenerationResponse(
            request_id=request.request_id,
            worker_id=self.worker_id,
            text=_message_text(message.get("content", "")),
            finish_reason=choice.get("finish_reason"),
            usage=usage,
        )

    async def stream_generate(
        self, request: WorkerGenerateRequest
    ) -> AsyncIterator[WorkerStreamChunk]:
        payload = build_openai_chat_request(request)
        payload["stream"] = True
        async with self._client.stream(
            "POST",
            self.request_path,
            json=payload,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                usage = _parse_usage(payload)
                choices = payload.get("choices") or []
                if not choices:
                    if usage is not None:
                        yield WorkerStreamChunk(usage=usage)
                    continue
                choice = choices[0] or {}
                delta = choice.get("delta") or {}
                text = _message_text(delta.get("content", ""))
                yield WorkerStreamChunk(
                    text=text,
                    finish_reason=choice.get("finish_reason"),
                    usage=usage,
                )
