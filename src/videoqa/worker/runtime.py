"""Worker runtime adapters shared by mock and real modes."""

from __future__ import annotations

import asyncio
import time
from contextlib import aclosing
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
    FocusInput,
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
    legacy: bool,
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
    native = usage.cached_tokens is not None and bool(usage.prompt_tokens)
    if native:
        prefix_queries, prefix_hits = usage.prompt_tokens, usage.cached_tokens
    elif not legacy:
        prefix_queries = prefix_hits = 0
    if not legacy:
        mm_queries = mm_hits = 0
    return TurnMetrics(
        request_id=request_id,
        worker_response_id=usage.response_id,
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
            attribution=("vllm_request_usage" if native else
                         "worker_counter_delta_single_concurrency" if legacy else "unavailable"),
        ),
        timing=TimingMetrics(
            queue_ms=0.0,
            engine_queue_ms=usage.engine_queue_ms,
            prefill_ms=usage.engine_prefill_ms,
            decode_ms=usage.engine_decode_ms,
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
        before = await self.worker.legacy_snapshot()
        usage = WorkerUsage()
        chunks: list[str] = []
        async with aclosing(self.worker.client.stream_generate(self.request)) as stream:
            async for chunk in stream:
                if chunk.finish_reason in {"abort", "error"}:
                    raise RuntimeError("vLLM terminated generation")
                if chunk.usage is not None:
                    usage = chunk.usage
                if chunk.text:
                    chunks.append(chunk.text)
                    if delay_seconds > 0:
                        await asyncio.sleep(delay_seconds)
                    yield chunk.text
        self.text = "".join(chunks)
        after = await self.worker.legacy_snapshot()
        self.metrics = _observation_metrics(
            request_id=self.request.request_id,
            started=self._started,
            before=before,
            after=after,
            usage=usage,
            legacy=self.worker.legacy,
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
        self.foreground_epoch = 0
        self.waiting_foreground = 0
        self.legacy = (max_concurrency == 1 and not getattr(spec, "per_request_metrics", False)
                       and (getattr(spec, "max_num_seqs", 1) or 1) == 1)

    async def legacy_snapshot(self) -> dict[str, float]:
        # Shared counters cannot be assigned to individual overlapping requests.
        return await self.client.metrics_snapshot() if self.legacy else {}

    async def health_check(self) -> WorkerHealthResponse:
        result = await self.client.health_check()
        self.ready = result.status == "ok"
        return result

    async def acquire(self, *, background: bool = False) -> float:
        # Remember arrivals even if a waiter is cancelled or finishes during tokenization.
        if not background:
            self.foreground_epoch += 1
        started = time.perf_counter()
        if not background:
            self.waiting_foreground += 1
        try:
            await self._slots.acquire()
        finally:
            if not background:
                self.waiting_foreground -= 1
        self.active_requests += 1
        return time.perf_counter() - started

    def idle_for_prefill(self) -> bool:
        return (self.ready and self.spec.enable_prefix_caching and not self.active_requests
                and not self.waiting_foreground and not self._slots.locked())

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
        focus: FocusInput | None = None,
        pair_first: bool = False,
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
            focus=focus,
            pair_first=pair_first,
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
        before = await self.legacy_snapshot()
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
        after = await self.legacy_snapshot()
        return RealGeneration(
            text=response.text,
            metrics=_observation_metrics(
                request_id=response.request_id,
                started=started,
                before=before,
                after=after,
                usage=response.usage,
                legacy=self.legacy,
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
        focus: FocusInput | None = None,
        pair_first: bool = False,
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
                focus=focus,
                pair_first=pair_first,
            ),
        )

    async def close(self) -> None:
        await self.client.close()
