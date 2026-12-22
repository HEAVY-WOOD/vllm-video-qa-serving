"""Deterministic mock worker with bounded concurrency."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import AsyncIterator

from videoqa.api.schemas import (
    CacheMetrics,
    ContextBudgetMetrics,
    TimingMetrics,
    TurnMetrics,
    UsageMetrics,
)
from videoqa.worker.protocol import WorkerHealthResponse


@dataclass(frozen=True)
class MockGeneration:
    text: str
    metrics: TurnMetrics

    async def tokens(self, delay_seconds: float = 0.0) -> AsyncIterator[str]:
        parts = self.text.split(" ")
        for index, part in enumerate(parts):
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)
            else:
                await asyncio.sleep(0)
            yield part if index == len(parts) - 1 else part + " "


class MockWorker:
    def __init__(
        self,
        worker_id: str,
        *,
        max_concurrency: int = 1,
        token_delay_seconds: float = 0.0,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        self.worker_id = worker_id
        self.ready = True
        self.max_concurrency = max_concurrency
        self.token_delay_seconds = token_delay_seconds
        self._slots = asyncio.Semaphore(max_concurrency)
        self.active_requests = 0

    async def health_check(self) -> WorkerHealthResponse:
        return WorkerHealthResponse(
            worker_id=self.worker_id,
            status="ok" if self.ready else "unavailable",
            detail="mock worker",
            model_loaded=None,
        )

    async def acquire(self) -> float:
        started = time.perf_counter()
        await self._slots.acquire()
        self.active_requests += 1
        return time.perf_counter() - started

    def release(self) -> None:
        if self.active_requests > 0:
            self.active_requests -= 1
        self._slots.release()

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
        history: list[object] | None = None,
    ) -> MockGeneration:
        text = (
            f"[mock:{self.worker_id}] turn {turn_number} answer to "
            f"{question}"
        )
        completion_tokens = len(text.split())
        prompt_tokens = 32 + len(question.split())
        metrics = TurnMetrics(
            request_id=f"{session_id}:{turn_id}",
            usage=UsageMetrics(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                video_tokens=None,
            ),
            context=ContextBudgetMetrics(
                prompt_tokens=prompt_tokens,
                estimated_prompt_tokens=prompt_tokens,
                max_tokens=max_tokens,
                remaining_tokens=max(0, 8192 - prompt_tokens - max_tokens),
                protected_video=include_video,
            ),
            cache=CacheMetrics(attribution="mock"),
            timing=TimingMetrics(
                queue_ms=0.0,
                prefill_ms=0.0,
                decode_ms=0.0,
                total_ms=0.0,
            ),
        )
        return MockGeneration(text=text, metrics=metrics)

    async def stream_generate(self, **kwargs) -> MockGeneration:
        return await self.generate(**kwargs)
