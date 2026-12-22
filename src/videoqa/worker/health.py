"""Health polling for configured worker adapters."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

from videoqa.worker.protocol import WorkerHealthResponse


@dataclass(frozen=True)
class WorkerHealthState:
    worker_id: str
    status: str
    checked_at: datetime
    detail: str | None = None
    model_loaded: bool | None = None


class WorkerHealthMonitor:
    def __init__(self, workers: dict[str, object]) -> None:
        self.workers = workers
        self.on_unavailable = {}
        self.states: dict[str, WorkerHealthState] = {}

    async def poll_once(self) -> dict[str, WorkerHealthState]:
        checked_at = datetime.now(timezone.utc)
        for worker_id, worker in self.workers.items():
            try:
                result: WorkerHealthResponse = await worker.health_check()
            except Exception as exc:
                result = WorkerHealthResponse(
                    worker_id=worker_id,
                    status="unavailable",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            worker.ready = result.status == "ok"
            if not worker.ready and worker_id in self.on_unavailable:
                self.on_unavailable[worker_id]()
            self.states[worker_id] = WorkerHealthState(
                worker_id=worker_id,
                status=result.status,
                checked_at=checked_at,
                detail=result.detail,
                model_loaded=result.model_loaded,
            )
        return dict(self.states)

    def all_ready(self) -> bool:
        return bool(self.workers) and all(
            getattr(worker, "ready", False) for worker in self.workers.values()
        )

    def any_ready(self) -> bool:
        return any(getattr(worker, "ready", False) for worker in self.workers.values())

    async def run_periodic(
        self,
        *,
        interval_seconds: float,
        stop_event: asyncio.Event,
    ) -> None:
        """Poll until stop_event is set. The caller owns task lifecycle."""
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        while not stop_event.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=interval_seconds
                )
            except asyncio.TimeoutError:
                continue
