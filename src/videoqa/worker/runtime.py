"""Worker runtime adapters shared by mock and real modes."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import AsyncIterator

from videoqa.api.schemas import (
    CacheMetrics,
    TimingMetrics,
    TurnMetrics,
    UsageMetrics,
)
from videoqa.worker.client import (
    VLLMWorkerClient,
    WorkerStreamChunk,
)
from videoqa.worker.launcher import WorkerLaunchConfig
from videoqa.worker.protocol import (
    WorkerGenerateRequest,
    WorkerHealthResponse,
    WorkerMessage,
    WorkerUsage,
)


def _observation_metrics(
    *,
    request_id: str,
    started: float,
    before: dict[str, float],
    after: dict[str, float],
    usage: WorkerUsage,
) -> TurnMetrics:
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    prefix_queries = max(
        0.0,
        after.get("vllm:prefix_cache_queries_total", 0.0)
        - before.get("vllm:prefix_cache_queries_total", 0.0),
    )
    prefix_hits = max(
        0.0,
        after.get("vllm:prefix_cache_hits_total", 0.0)
        - before.get("vllm:prefix_cache_hits_total", 0.0),
    )
    mm_queries = max(
        0.0,
        after.get("vllm:mm_cache_queries_total", 0.0)
        - before.get("vllm:mm_cache_queries_total", 0.0),
    )
    mm_hits = max(
        0.0,
        after.get("vllm:mm_cache_hits_total", 0.0)
        - before.get("vllm:mm_cache_hits_total", 0.0),
    )
    return TurnMetrics(
        request_id=request_id,
        usage=UsageMetrics(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            video_tokens=None,
        ),
        cache=CacheMetrics(
            prefix_cache_queries=round(prefix_queries) if prefix_queries > 0 else None,
            prefix_hit_tokens=round(prefix_hits) if prefix_queries > 0 else None,
            prefix_hit_ratio=(
                min(1.0, prefix_hits / prefix_queries)
                if prefix_queries > 0
                else None
            ),
            mm_cache_queries=round(mm_queries) if mm_queries > 0 else None,
            mm_cache_hits=round(mm_hits) if mm_queries > 0 else None,
            mm_cache_hit_ratio=(
                min(1.0, mm_hits / mm_queries)
                if mm_queries > 0
                else None
            ),
            attribution="worker_counter_delta_single_concurrency",
        ),
        timing=TimingMetrics(
            queue_ms=0.0,
            prefill_ms=elapsed_ms,
            decode_ms=0.0,
            total_ms=elapsed_ms,
        ),
    )


@dataclass(frozen=True)
class RealGeneration:
    text: str
    metrics: TurnMetrics


class RealStreamGeneration:
    def __init__(
        self,
        worker: "RealVLLMWorker",
        request: WorkerGenerateRequest,
    ) -> None:
        self.worker = worker
        self.request = request
        self.metrics: TurnMetrics | None = None
        self.text = ""
        self._started = 0.0

    async def tokens(self, delay_seconds: float = 0.0) -> AsyncIterator[str]:
        self._started = time.perf_counter()
        before = await self.worker.client.metrics_snapshot()
        usage = WorkerUsage()
        chunks: list[str] = []
        async for chunk in self.worker.client.stream_generate(self.request):
            if chunk.usage is not None:
                usage = chunk.usage
            if chunk.text:
                chunks.append(chunk.text)
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
                yield chunk.text
        self.text = "".join(chunks)
        after = await self.worker.client.metrics_snapshot()
        self.metrics = _observation_metrics(
            request_id=self.request.request_id,
            started=self._started,
            before=before,
            after=after,
            usage=usage,
        )


class RealVLLMWorker:
    """Bounded adapter around one already-running vLLM HTTP worker."""

    def __init__(
        self,
        spec: WorkerLaunchConfig,
        *,
        client: VLLMWorkerClient | None = None,
        max_concurrency: int = 1,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        self.worker_id = spec.worker_id
        self.spec = spec
        self.client = client or VLLMWorkerClient(
            worker_id=spec.worker_id,
            endpoint=spec.endpoint(),
            health_path=spec.health_path,
            request_path=spec.request_path,
        )
        self.ready = False
        self.max_concurrency = max_concurrency
        self._slots = asyncio.Semaphore(max_concurrency)
        self.active_requests = 0

    async def health_check(self) -> WorkerHealthResponse:
        result = await self.client.health_check()
        self.ready = result.status == "ok"
        return result

    async def acquire(self) -> float:
        started = time.perf_counter()
        await self._slots.acquire()
        self.active_requests += 1
        return time.perf_counter() - started

    def release(self) -> None:
        if self.active_requests > 0:
            self.active_requests -= 1
        self._slots.release()

    def _request(
        self,
        *,
        session_id: str,
        turn_id: str,
        question: str,
        video_path: str,
        model: str | None,
        max_tokens: int,
        temperature: float,
        include_video: bool,
        history: list[WorkerMessage] | None,
        stream: bool,
    ) -> WorkerGenerateRequest:
        return WorkerGenerateRequest(
            request_id=f"{session_id}:{turn_id}",
            session_id=session_id,
            turn_id=turn_id,
            model=model or "qwen2.5-vl-7b-instruct",
            video_path=video_path,
            include_video=include_video,
            question=question,
            history=history or [],
            max_tokens=max_tokens,
            temperature=temperature,
            stream=stream,
        )

    async def generate(
        self,
        *,
        session_id: str,
        turn_id: str,
        question: str,
        turn_number: int,
        video_path: str | None = None,
        model: str | None = None,
        max_tokens: int = 256,
        temperature: float = 0.1,
        include_video: bool = True,
        history: list[WorkerMessage] | None = None,
    ) -> RealGeneration:
        if not video_path:
            raise ValueError("video_path is required for a real worker")
        started = time.perf_counter()
        before = await self.client.metrics_snapshot()
        response = await self.client.generate(
            self._request(
                session_id=session_id,
                turn_id=turn_id,
                question=question,
                video_path=video_path,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                include_video=include_video,
                history=history,
                stream=False,
            )
        )
        after = await self.client.metrics_snapshot()
        return RealGeneration(
            text=response.text,
            metrics=_observation_metrics(
                request_id=response.request_id,
                started=started,
                before=before,
                after=after,
                usage=response.usage,
            ),
        )

    async def stream_generate(
        self,
        *,
        session_id: str,
        turn_id: str,
        question: str,
        turn_number: int,
        video_path: str | None = None,
        model: str | None = None,
        max_tokens: int = 256,
        temperature: float = 0.1,
        include_video: bool = True,
        history: list[WorkerMessage] | None = None,
    ) -> RealStreamGeneration:
        if not video_path:
            raise ValueError("video_path is required for a real worker")
        return RealStreamGeneration(
            self,
            self._request(
                session_id=session_id,
                turn_id=turn_id,
                question=question,
                video_path=video_path,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                include_video=include_video,
                history=history,
                stream=True,
            ),
        )

    async def close(self) -> None:
        await self.client.close()
