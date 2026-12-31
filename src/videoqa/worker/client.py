"""HTTP adapter for a vLLM OpenAI-compatible worker."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from itertools import groupby
from typing import Any, AsyncIterator

import httpx

from videoqa.gateway.prefix import fingerprint
from videoqa.worker.protocol import (
    FocusInput,
    PromptCount,
    WorkerGenerateRequest,
    WorkerGenerationResponse,
    WorkerHealthResponse,
    WorkerMessage,
    WorkerUsage,
)


class TokenizeError(RuntimeError):
    """The worker did not provide a reliable prompt count."""


def build_chat_messages(
    history: list[WorkerMessage], *, question: str, video_path: str, include_video: bool,
    focus: FocusInput | None = None, pair_first: bool = False,
    first_clip_only: bool = False,
) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [{"type": "text", "text": question}]
    if include_video:
        content.insert(0, {"type": "video_url", "video_url": {"url": f"file://{video_path}"}})
    messages = [{"role": msg.role, "content": msg.content} for msg in history]
    messages.append({"role": "user", "content": content})
    if first_clip_only and not (pair_first and isinstance(focus, list) and len(focus) == 2):
        raise ValueError("first_clip_only requires an ordered comparison pair")
    if not focus:
        return messages

    clips = focus if isinstance(focus, list) else [focus]
    windows = [(clip.start_ms, clip.end_ms) for clip in clips]
    # Anchor media to the first matching turn in this consecutive run. Reconstruct
    # it after trimming too. Never attach new frames to an unrelated older question.
    anchor = len(history)
    if isinstance(focus, list):
        for index in range(len(history) - 1, -1, -1):
            msg = history[index]
            if msg.role == "user":
                if msg.focus_windows != windows:
                    break
                anchor = index

    original = messages[anchor]["content"]
    parts = list(original) if isinstance(original, list) else [{"type": "text", "text": original}]
    # Keep the global video in place. Move only the anchored question, including
    # when that anchor is reconstructed from history on a subsequent comparison.
    tail = []
    # Put a text-only local question immediately after its evidence, including
    # when replaying the same anchor. Keep the global first-turn prefix intact.
    if (pair_first and len(clips) == 2) or (
        len(clips) == 1 and all(part["type"] == "text" for part in parts)
    ):
        tail = [part for part in parts if part["type"] == "text"]
        parts = [part for part in parts if part["type"] != "text"]
    for number, clip in enumerate(clips, 1):
        span = f"{clip.start_ms / 1000:g} 到 {clip.end_ms / 1000:g} 秒"
        if len(clips) == 1:
            label = f"原片 {span}的局部视频："
        else:
            slot = "A" if number == 1 else "B"
            label = f"片段{slot}（第{number}段，原片 {span}），按提问顺序编号。"
            # Only reference an answer if it belongs to this exact interval and
            # survived context trimming. Never write derived text back to history.
            for j in range(len(history) - 2, -1, -1):
                previous, reply = history[j], history[j + 1]
                if (previous.role == "user" and previous.focus_windows == [windows[number - 1]]
                        and reply.role == "assistant" and isinstance(reply.content, str)):
                    note = reply.content.strip()
                    if len(note) > 4:
                        label += f"此前针对这段的回答（仅供核对）：「{note[:100]}」"
                    break
        parts.extend([
            {"type": "text", "text": "\n" + label},
            {"type": "video_url", "video_url": {"url": f"file://{clip.path}"}},
        ])
        if first_clip_only:
            # Preserve the exact pair label, including any real prior answer.
            # A standalone single clip uses a different instruction and cannot match.
            if anchor != len(history):
                raise ValueError("cannot shorten an existing conversation turn")
            messages[anchor]["content"] = parts
            return messages
    if len(clips) == 2:
        instruction = (
            "根据刚才两段视频回答问题。比较时用一句话说明A和B最明显的视觉差异。"
            "以画面为准，不要照抄此前回答，不要推测两段之间发生了什么。"
        )
    else:
        instruction = (
            "只依据最后一段局部视频回答本轮问题。不要根据全片主题推测，"
            "看不清的细节请说明无法确认。"
        )
    parts.append({"type": "text", "text": instruction})
    if tail:
        parts.extend([dict(part, text="\n" + part["text"]) for part in tail])
    if len(clips) == 1:
        parts.append({"type": "text", "text": "\n回答时请指出画面中具体可见的颜色、位置或动作作为依据。"})
    messages[anchor]["content"] = parts
    if anchor < len(history):
        content.append({"type": "text", "text": "\n请依据刚才提供的局部画面回答。"})
    return messages


def build_openai_chat_request(request: WorkerGenerateRequest) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": request.model,
        "messages": build_chat_messages(
            request.history,
            question=request.question,
            video_path=request.video_path,
            include_video=request.include_video,
            focus=request.focus,
            pair_first=request.pair_first,
            first_clip_only=request.first_clip_only,
        ),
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


def _parse_usage(payload: dict[str, Any], request_id: str) -> WorkerUsage | None:
    response_id = payload.get("id")
    if response_id is not None and response_id != "chatcmpl-" + request_id:
        raise RuntimeError("vLLM returned a mismatched completion ID")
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
    details = raw.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if (response_id is None or type(cached) is not int or type(prompt_tokens) is not int
            or not 0 <= cached <= prompt_tokens):
        cached = None
    timings = payload.get("metrics")

    def elapsed(key: str) -> float | None:
        value = timings.get(key) if isinstance(timings, dict) and response_id else None
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            return float(value)
        return None

    return WorkerUsage(
        response_id=response_id,
        cached_tokens=cached,
        engine_queue_ms=elapsed("queue_time_ms"),
        # vLLM 0.31 reports first_token_ts - scheduled_ts, excluding queue.
        engine_prefill_ms=elapsed("time_to_first_token_ms"),
        engine_decode_ms=elapsed("generation_time_ms"),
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
        self.predict_prefix = False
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

    async def tokenize(
        self,
        history: list[WorkerMessage],
        *,
        model: str,
        question: str,
        video_path: str,
        include_video: bool,
        focus: FocusInput | None = None,
        pair_first: bool = False,
        first_clip_only: bool = False,
    ) -> PromptCount:
        messages = build_chat_messages(
            history, question=question, video_path=video_path, include_video=include_video,
            focus=focus, pair_first=pair_first, first_clip_only=first_clip_only,
        )
        try:
            response = await self._client.post(
                "/tokenize",
                json={"model": model, "messages": messages, "add_generation_prompt": True},
            )
            response.raise_for_status()
            payload = response.json()
            payload.pop("prefix_blocks", None)
            result = PromptCount.model_validate(payload)
            # Count actual expanded Qwen video placeholders, excluding chat delimiters.
            ids = payload.get("tokens")
            if "qwen2.5-vl" in model.lower() and isinstance(ids, list) and len(ids) == result.count:
                if self.predict_prefix:
                    result.prefix_blocks = fingerprint(model, messages, ids)
                result.video_counts = [sum(1 for _ in run) for token, run in groupby(ids) if token == 151656]
                result.video_tokens = sum(result.video_counts) or None
            return result
        except (httpx.HTTPError, ValueError) as exc:
            # Never interpret network, media or template errors as a length signal.
            raise TokenizeError("worker /tokenize failed or returned an invalid count") from exc

    async def idle_kv_capacity(self) -> tuple[int, float] | None:
        """Require one idle engine and an unambiguous KV capacity and usage gauge."""
        try:
            response = await self._client.get(self.metrics_path, timeout=0.5)
            response.raise_for_status()
            gauges = {"vllm:num_requests_running", "vllm:num_requests_waiting",
                      "vllm:kv_cache_usage_perc"}
            values = {}
            capacities = []
            for line in response.text.splitlines():
                name = line.partition("{")[0].partition(" ")[0]
                if name in gauges:
                    if name in values:
                        return None
                    values[name] = float(line.split()[-1])
                if name == "vllm:cache_config_info":
                    match = re.search(r'\bkv_cache_size_tokens="(\d+)"', line)
                    if not match:
                        return None
                    capacities.append(int(match[1]))
            usage = values.get("vllm:kv_cache_usage_perc", -1)
            if (len(capacities) == 1 and capacities[0] > 0 and 0 <= usage <= 1
                    and values.get("vllm:num_requests_running") == 0
                    and values.get("vllm:num_requests_waiting") == 0):
                return capacities[0], usage
        except (httpx.HTTPError, ValueError):
            pass
        return None

    async def idle_for_prefill(self) -> bool:
        """Fail closed if another gateway is using this engine or metrics are unavailable."""
        response = await self._client.get(self.metrics_path, timeout=0.5)
        response.raise_for_status()
        missing = {"vllm:num_requests_running", "vllm:num_requests_waiting"}
        for line in response.text.splitlines():
            key = line.partition("{")[0].partition(" ")[0]
            if key in {"vllm:num_requests_running", "vllm:num_requests_waiting"}:
                if float(line.split()[-1]) != 0:
                    return False
                missing.discard(key)
        return not missing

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
            headers={"X-Request-Id": request.request_id},
            json=build_openai_chat_request(request),
        )
        response.raise_for_status()
        payload = response.json()
        choices = payload.get("choices") or []
        if not choices:
            raise RuntimeError("worker response has no choices")
        choice = choices[0]
        message = choice.get("message") or {}
        usage = _parse_usage(payload, request.request_id) or WorkerUsage()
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
            headers={"X-Request-Id": request.request_id},
            json=payload,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line.startswith("event:") and line[6:].strip() == "error":
                    raise RuntimeError("vLLM reported a streaming error")
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    return
                payload = json.loads(raw)
                if not isinstance(payload, dict) or "error" in payload:
                    raise RuntimeError("Invalid vLLM stream event")
                usage = _parse_usage(payload, request.request_id)
                choices = payload.get("choices") or []
                if not choices:
                    if usage is not None:
                        yield WorkerStreamChunk(usage=usage)
                    continue
                choice = choices[0] or {}
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if content is not None and not isinstance(content, (str, list)):
                    raise RuntimeError("Invalid vLLM text delta")
                text = _message_text(content or "")
                yield WorkerStreamChunk(
                    text=text,
                    finish_reason=choice.get("finish_reason"),
                    usage=usage,
                )
            raise RuntimeError("vLLM stream closed before [DONE]")
