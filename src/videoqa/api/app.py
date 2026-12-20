"""Gateway application for the stage-6 configurable worker service loop.

The default server91 configuration remains mock mode. Real mode creates only an
HTTP adapter object. It does not start a subprocess or load a model.
"""

from __future__ import annotations

import asyncio
import os
import json
import shutil
import time
from pathlib import Path
from typing import AsyncIterator, Callable

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import Response as FastAPIResponse
from fastapi.responses import StreamingResponse

from videoqa.api.schemas import (
    DoneEvent,
    ErrorEvent,
    HealthResponse,
    MetricsEvent,
    SessionCreateRequest,
    SessionCreateResponse,
    SessionResponse,
    SessionTurnMeta,
    TokenEvent,
    TurnMetrics,
    TurnRequest,
    VideoStatus,
    VideoUploadResponse,
)
from videoqa.config import data_root_from_config, load_config
from videoqa.errors import VideoProbeError, VideoValidationError
from videoqa.gateway.session_registry import SessionNotFound, SessionRegistry
from videoqa.observability.metrics import GatewayMetrics
from videoqa.video.storage import VideoStorage
from videoqa.worker.health import WorkerHealthMonitor
from videoqa.worker.launcher import WorkerLaunchConfig
from videoqa.worker.mock import MockWorker
from videoqa.worker.runtime import RealVLLMWorker


def _sse(event: str, payload: object) -> str:
    if hasattr(payload, "model_dump"):
        data = payload.model_dump(mode="json")
    else:
        data = payload
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(
    config_path: str | Path | None = None,
    *,
    worker_client_factory: Callable[[WorkerLaunchConfig], object] | None = None,
) -> FastAPI:
    config = load_config(config_path)
    data_root = data_root_from_config(config)
    gateway = config.get("gateway", {})
    routing = config.get("routing", {})
    mock_config = config.get("mock", {})
    worker_mode = str(config.get("worker_mode", "mock")).lower()
    max_size_mb = int(gateway.get("max_video_size_mb", 512))
    max_duration_s = int(gateway.get("max_video_duration_s", 600))
    max_concurrency = int(routing.get("max_concurrent_requests_per_worker", 1))
    token_delay_seconds = float(mock_config.get("token_delay_ms", 0)) / 1000.0

    worker_configs = config.get("workers") or [
        {"id": "mock-worker-0", "gpu": "none", "port": 0}
    ]
    if worker_mode == "real":
        if not worker_configs:
            raise ValueError("real mode requires at least one worker")
        workers = {}
        for worker_spec in worker_configs:
            worker_config = WorkerLaunchConfig.from_server_config(
                config, worker_spec
            )
            client = (
                worker_client_factory(worker_config)
                if worker_client_factory is not None
                else None
            )
            workers[worker_config.worker_id] = RealVLLMWorker(
                worker_config,
                client=client,
                max_concurrency=max_concurrency,
            )
    elif worker_mode == "mock":
        worker_ids = [str(item["id"]) for item in worker_configs]
        workers = {
            worker_id: MockWorker(
                worker_id,
                max_concurrency=max_concurrency,
                token_delay_seconds=token_delay_seconds,
            )
            for worker_id in worker_ids
        }
    else:
        raise ValueError(f"unsupported worker_mode: {worker_mode}")

    worker_ids = list(workers)
    metrics = GatewayMetrics()
    health_monitor = WorkerHealthMonitor(workers)

    app = FastAPI(
        title="vLLM Video QA Serving",
        version="0.1.0",
        description="Stage-6 gateway with configurable mock or real worker mode.",
    )
    app.state.config = config
    app.state.video_storage = VideoStorage(
        data_root / "videos",
        max_size_bytes=max_size_mb * 1024 * 1024,
        max_duration_ms=max_duration_s * 1000,
    )
    app.state.workers = workers
    app.state.worker_mode = worker_mode
    app.state.health_monitor = health_monitor
    app.state.workers_started = health_monitor.any_ready()
    app.state.sessions = SessionRegistry(worker_ids)
    app.state.metrics = metrics

    @app.post(
        "/v1/videos",
        response_model=VideoUploadResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["videos"],
    )
    async def upload_video(file: UploadFile = File(...)) -> VideoUploadResponse:
        try:
            video_id, path, metadata = await app.state.video_storage.save_and_probe(file)
        except VideoValidationError as exc:
            metrics.record_http("/v1/videos", 413)
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except VideoProbeError as exc:
            metrics.record_http("/v1/videos", 422)
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        metrics.record_http("/v1/videos", 201)
        return VideoUploadResponse(
            video_id=video_id,
            path=str(path),
            filename=Path(file.filename or path.name).name,
            size_bytes=path.stat().st_size,
            duration_ms=metadata.duration_ms,
            width=metadata.width,
            height=metadata.height,
            fps=metadata.fps,
            codec=metadata.codec,
            status=VideoStatus.READY,
        )

    @app.post(
        "/v1/sessions",
        response_model=SessionCreateResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["sessions"],
    )
    async def create_session(request: SessionCreateRequest) -> SessionCreateResponse:
        video_path = app.state.video_storage.find_video(request.video_id)
        if video_path is None:
            metrics.record_http("/v1/sessions", 404)
            raise HTTPException(status_code=404, detail="video_id not found")
        session = app.state.sessions.create(request.video_id, request.model)
        metrics.record_http("/v1/sessions", 201)
        return SessionCreateResponse(
            session_id=session.session_id,
            video_id=session.video_id,
            model=session.model,
            worker_id=session.worker_id,
            turn_count=session.turn_count,
            status="created",
        )

    @app.post(
        "/v1/sessions/{session_id}/turns",
        response_class=StreamingResponse,
        tags=["sessions"],
    )
    async def create_turn(
        session_id: str,
        request: TurnRequest,
        http_request: Request,
    ) -> StreamingResponse:
        await app.state.health_monitor.poll_once()
        app.state.workers_started = app.state.health_monitor.any_ready()
        try:
            session, turn_id, turn_number = app.state.sessions.begin_turn(session_id)
        except SessionNotFound as exc:
            metrics.record_http("/v1/sessions/{session_id}/turns", 404)
            raise HTTPException(status_code=404, detail="session_id not found") from exc
        except ValueError as exc:
            metrics.record_http("/v1/sessions/{session_id}/turns", 409)
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        video_path = app.state.video_storage.find_video(session.video_id)
        if video_path is None:
            metrics.record_http("/v1/sessions/{session_id}/turns", 404)
            raise HTTPException(status_code=404, detail="session video not found")

        session_history = app.state.sessions.history(session_id)
        include_video = not session_history
        stored_user_content = (
            [
                {
                    "type": "video_url",
                    "video_url": {"url": f"file://{video_path}"},
                },
                {"type": "text", "text": request.question},
            ]
            if include_video
            else request.question
        )
        worker = app.state.workers.get(session.worker_id)
        if worker is None or not worker.ready:
            spillover = bool(routing.get("spillover_on_unhealthy_worker", False))
            replacement = next(
                (
                    candidate
                    for candidate in app.state.workers.values()
                    if candidate.ready and candidate.worker_id != session.worker_id
                ),
                None,
            )
            if spillover and replacement is not None:
                session = app.state.sessions.reassign(
                    session_id, replacement.worker_id
                )
                worker = replacement
            else:
                metrics.record_http("/v1/sessions/{session_id}/turns", 503)
                raise HTTPException(
                    status_code=503,
                    detail="assigned worker is unavailable",
                )

        async def event_stream() -> AsyncIterator[str]:
            acquired = False
            started = time.perf_counter()
            try:
                wait_seconds = await worker.acquire()
                acquired = True
                metrics.worker_queue_wait.labels(worker_id=worker.worker_id).observe(
                    wait_seconds
                )
                metrics.worker_active.labels(worker_id=worker.worker_id).set(
                    worker.active_requests
                )
                request_id = f"{session.session_id}:{turn_id}"
                yield _sse(
                    "meta",
                    SessionTurnMeta(
                        session_id=session.session_id,
                        turn_id=turn_id,
                        worker_id=session.worker_id,
                        request_id=request_id,
                    ),
                )
                generation = await worker.stream_generate(
                    session_id=session.session_id,
                    turn_id=turn_id,
                    question=request.question,
                    turn_number=turn_number,
                    video_path=str(video_path),
                    model=session.model,
                    max_tokens=request.max_tokens,
                    temperature=request.temperature,
                    include_video=include_video,
                    history=session_history,
                )
                async for token in generation.tokens(
                    getattr(worker, "token_delay_seconds", 0.0)
                ):
                    if await http_request.is_disconnected():
                        raise asyncio.CancelledError
                    yield _sse("token", TokenEvent(text=token))
                generation_metrics = generation.metrics
                if generation_metrics is None:
                    generation_metrics = TurnMetrics(request_id=request_id)
                app.state.sessions.mark_success(
                    session_id,
                    question=request.question,
                    answer=generation.text,
                    user_content=stored_user_content,
                )
                metrics.turns.labels(outcome="success").inc()
                metrics.record_http("/v1/sessions/{session_id}/turns", 200)
                yield _sse("metrics", MetricsEvent(metrics=generation_metrics))
                yield _sse("done", DoneEvent(turn_id=turn_id))
            except asyncio.CancelledError:
                app.state.sessions.mark_cancelled(session_id)
                metrics.sse_disconnects.inc()
                metrics.turns.labels(outcome="cancelled").inc()
                metrics.record_http("/v1/sessions/{session_id}/turns", 499)
                raise
            except Exception as exc:
                app.state.sessions.mark_error(session_id, str(exc))
                metrics.session_errors.inc()
                metrics.turns.labels(outcome="error").inc()
                metrics.record_http("/v1/sessions/{session_id}/turns", 500)
                yield _sse(
                    "error",
                    ErrorEvent(code="worker_error", message=str(exc)[:300]),
                )
            finally:
                if acquired:
                    worker.release()
                    metrics.worker_active.labels(worker_id=worker.worker_id).set(
                        worker.active_requests
                    )
                metrics.turn_duration.observe(time.perf_counter() - started)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get(
        "/v1/sessions/{session_id}",
        response_model=SessionResponse,
        tags=["sessions"],
    )
    async def get_session(session_id: str) -> SessionResponse:
        try:
            session = app.state.sessions.get(session_id)
        except SessionNotFound as exc:
            metrics.record_http("/v1/sessions/{session_id}", 404)
            raise HTTPException(status_code=404, detail="session_id not found") from exc
        metrics.record_http("/v1/sessions/{session_id}", 200)
        return SessionResponse(
            session_id=session.session_id,
            video_id=session.video_id,
            worker_id=session.worker_id,
            turn_count=session.turn_count,
            last_request_at=session.last_request_at,
            status=session.status,
            last_error=session.last_error,
            error_count=session.error_count,
            recovery_count=session.recovery_count,
            cancelled_count=session.cancelled_count,
        )

    @app.delete("/v1/sessions/{session_id}", tags=["sessions"])
    async def delete_session(session_id: str) -> dict[str, object]:
        try:
            session = app.state.sessions.delete(session_id)
        except SessionNotFound as exc:
            metrics.record_http("/v1/sessions/{session_id}", 404)
            raise HTTPException(status_code=404, detail="session_id not found") from exc
        metrics.record_http("/v1/sessions/{session_id}", 200)
        return {
            "session_id": session.session_id,
            "status": "deleted",
            "video_deleted": False,
        }

    @app.get("/healthz", response_model=HealthResponse, tags=["health"])
    async def healthz() -> HealthResponse:
        metrics.record_http("/healthz", 200)
        return HealthResponse(status="ok", component="gateway")

    @app.get("/readyz", response_model=HealthResponse, tags=["health"])
    async def readyz(response: Response) -> HealthResponse:
        await app.state.health_monitor.poll_once()
        app.state.workers_started = app.state.health_monitor.any_ready()
        checks = {
            "data_root": data_root.is_dir(),
            "video_root": app.state.video_storage.root.is_dir(),
            "ffprobe": shutil.which("ffprobe") is not None,
            "workers": bool(app.state.workers_started),
        }
        if all(checks.values()):
            metrics.record_http("/readyz", 200)
            return HealthResponse(
                status="ok",
                component="gateway",
                detail=(
                    f"worker_mode={app.state.worker_mode}; "
                    f"ready_workers={','.join(worker_id for worker_id, worker in app.state.workers.items() if worker.ready)}"
                ),
            )
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        metrics.record_http("/readyz", 503)
        missing = ", ".join(name for name, passed in checks.items() if not passed)
        return HealthResponse(
            status="unavailable",
            component="gateway",
            detail=f"not ready: {missing}",
        )

    @app.get("/metrics", tags=["health"])
    async def metrics_endpoint() -> FastAPIResponse:
        payload, content_type = metrics.exposition()
        return FastAPIResponse(content=payload, media_type=content_type)

    return app


app = create_app(os.getenv("VIDEOQA_CONFIG"))
