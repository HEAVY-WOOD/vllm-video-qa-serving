"""Gateway application for the stage-6 configurable worker service loop.

The default server91 configuration remains mock mode. Real mode creates only an
HTTP adapter for each existing model server. Video sampling runs via FFmpeg.
"""

from __future__ import annotations

import asyncio
import os
import json
import shutil
import time
from contextlib import ExitStack, aclosing, asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Callable

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import Response as FastAPIResponse
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from videoqa import __version__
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
from videoqa.context_budget import (
    ContextBudgetExceeded,
    ContextBudgetManager,
    build_context_metrics,
)
from videoqa.errors import VideoProbeError, VideoValidationError
from videoqa.gateway.admission import PrefillAdmission
from videoqa.gateway.comparison import ComparisonWarmer
from videoqa.gateway.session_registry import SessionNotFound, SessionRegistry
from videoqa.observability.metrics import GatewayMetrics
from videoqa.video.focus import extract_focus
from videoqa.video.memory import ClipCache, as_clips
from videoqa.video.sampling import VideoSampler
from videoqa.video.storage import VideoStorage
from videoqa.worker.client import TokenizeError
from videoqa.worker.health import WorkerHealthMonitor
from videoqa.worker.launcher import WorkerLaunchConfig
from videoqa.worker.mock import MockWorker
from videoqa.worker.protocol import PromptCount, WorkerMessage
from videoqa.worker.runtime import RealVLLMWorker


def _sse(event: str, payload: object) -> str:
    if hasattr(payload, "model_dump"):
        data = payload.model_dump(mode="json")
    else:
        data = payload
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class _TurnStream(StreamingResponse):
    """Release the preflight slot even if the client leaves before the first event."""

    def __init__(self, stream: AsyncIterator[str], release: Callable[[], None]) -> None:
        super().__init__(
            stream,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            # A failed ASGI send leaves the generator suspended at yield.
            async with aclosing(self.body_iterator):
                await super().__call__(scope, receive, send)
        finally:
            self._release()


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
    context_config = config.get("context", {})
    worker_mode = str(config.get("worker_mode", "mock")).lower()
    max_size_mb = int(gateway.get("max_video_size_mb", 512))
    max_duration_s = int(gateway.get("max_video_duration_s", 600))
    max_concurrency = int(routing.get("max_concurrent_requests_per_worker", 1))
    token_delay_seconds = float(mock_config.get("token_delay_ms", 0)) / 1000.0
    default_context_limit = int(context_config.get("max_model_len", 8192))
    video_token_reserve = int(context_config.get("video_token_reserve", 2048))
    context_safety_margin = int(context_config.get("safety_margin_tokens", 128))

    worker_configs = config.get("workers") or [
        {"id": "mock-worker-0", "gpu": "none", "port": 0}
    ]
    if worker_mode == "real":
        if not worker_configs:
            raise ValueError("real mode requires at least one worker")
        workers = {}
        context_limits: dict[str, int] = {}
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
            context_limits[worker_config.worker_id] = (
                worker_config.max_model_len or default_context_limit
            )
    elif worker_mode == "mock":
        worker_ids = [str(item["id"]) for item in worker_configs]
        context_limits = {worker_id: default_context_limit for worker_id in worker_ids}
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
    visual_budget = int(context_config.get("visual_token_budget", 0))
    local_budget = int(context_config.get("local_video_token_budget", 0))
    if local_budget and not 288 <= local_budget <= visual_budget - 256:
        raise ValueError("local_video_token_budget requires space for both video inputs")
    sampler = None
    if worker_mode == "real" and visual_budget:
        sampler = VideoSampler(min(
            visual_budget - local_budget, min(context_limits.values()) - context_safety_margin - 256 - local_budget
        ))
    use_memory = bool(sampler and local_budget and context_config.get("local_video_memory", False))
    if use_memory and local_budget < 576:
        raise ValueError("local_video_memory needs at least 576 local tokens for comparison")
    clip_cache = ClipCache(
        int(context_config.get("local_cache_entries", 32)),
        prefetch=context_config.get("comparison_prefetch", "disabled"),
    )
    metrics = GatewayMetrics()
    prefix_mode = context_config.get("comparison_prefix", "disabled")
    if prefix_mode not in ("disabled", "reorder", "precompute", "cost_aware", "preemptible"):
        raise ValueError("invalid comparison_prefix")
    speculate = prefix_mode in ("precompute", "cost_aware", "preemptible")
    if speculate and (
        not use_memory or clip_cache.prefetch == "disabled" or clip_cache.capacity < 4
        or not all(w.spec.enable_prefix_caching for w in workers.values())
        or (max_concurrency > 1 and prefix_mode != "preemptible")
    ):
        raise ValueError("comparison_prefix speculation requires real APC workers (multi-slot uses preemptible), "
                         "local memory, comparison prefetch and four cache entries")
    warmer = ComparisonWarmer(clip_cache, metrics, context_safety_margin,
                              cost_aware=prefix_mode == "cost_aware",
                              preemptible=prefix_mode == "preemptible")
    health_monitor = WorkerHealthMonitor(workers)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            await warmer.clear()
            await clip_cache.clear()

    app = FastAPI(
        lifespan=lifespan,
        title="vLLM Video QA Serving",
        version=__version__,
        description="Framewise video QA gateway with mock and vLLM workers.",
    )
    app.state.config = config
    app.state.clip_cache = clip_cache
    app.state.comparison_warmer = warmer
    app.state.video_storage = VideoStorage(
        data_root / "videos",
        max_size_bytes=max_size_mb * 1024 * 1024,
        max_duration_ms=max_duration_s * 1000,
    )
    app.state.workers = workers
    app.state.admission = {
        wid: PrefillAdmission(
            routing.get("prefill_admission", "continuous"),
            routing.get("long_prefill_tokens", 2048),
            routing.get("max_prefill_wait_ms", 1600),
            routing.get("protect_initial_prefill", False),
            cache_capacity=routing.get("cache_capacity_tokens", 28672),
            cache_ttl=routing.get("cache_ttl_seconds", 30),
            fast_tokens=routing.get("fast_prefill_tokens", 256),
        )
        for wid in workers if worker_mode == "real"
    }
    for wid, gate in app.state.admission.items():
        if gate.ledger:
            if not workers[wid].spec.enable_prefix_caching:
                raise ValueError("cache_aware requires APC")
            workers[wid].client.predict_prefix = True
            warmer.ledgers[wid] = gate.ledger
            health_monitor.on_unavailable[wid] = gate.ledger.reset
    app.state.worker_mode = worker_mode
    app.state.health_monitor = health_monitor
    app.state.workers_started = health_monitor.any_ready()
    app.state.sessions = SessionRegistry(worker_ids)
    app.state.metrics = metrics
    app.state.context_limits = context_limits
    app.state.context_managers = {
        worker_id: ContextBudgetManager(
            max_model_len=limit,
            video_token_reserve=video_token_reserve,
            safety_margin_tokens=context_safety_margin,
        )
        for worker_id, limit in context_limits.items()
    }

    @app.post(
        "/v1/videos",
        response_model=VideoUploadResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["videos"],
    )
    async def upload_video(file: UploadFile = File(...)) -> VideoUploadResponse:
        try:
            video_id, path, metadata = await app.state.video_storage.save_and_probe(file)
            sampling = None
            if sampler is not None:
                try:
                    _, sampling = await sampler.prepare(path, metadata)
                except (VideoProbeError, VideoValidationError, OSError, asyncio.CancelledError):
                    path.unlink(missing_ok=True)
                    raise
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
            sampling=sampling,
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
        received = time.perf_counter()
        try:
            session = app.state.sessions.get(session_id)
        except SessionNotFound as exc:
            metrics.record_http("/v1/sessions/{session_id}/turns", 404)
            raise HTTPException(status_code=404, detail="session not found") from exc
        # Serialize only this conversation through SSE completion. Different
        # conversations may tokenize and generate concurrently on the same worker.
        gate = session.turn_lock
        await gate.acquire()
        try:
            return await run_turn(session_id, request, http_request, received, gate)
        except BaseException:
            gate.release()
            raise

    async def run_turn(
        session_id: str, request: TurnRequest, http_request: Request,
        received: float, gate: asyncio.Lock,
    ) -> StreamingResponse:
        session_wait_ms = (time.perf_counter() - received) * 1000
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
                if warmer.cost_aware or warmer.preemptible:
                    await warmer.clear(session_id, abandon=True)
                for ledger in warmer.ledgers.values():
                    ledger.entries.pop(session_id, None)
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

        # Worker admission is independent of the engine scheduling limit.
        started = time.perf_counter()
        policy = warmer.policies.get(worker.worker_id)
        candidate = policy.arrival(session_id, turn_number, received) if policy else None
        wait_seconds = await worker.acquire()
        active = metrics.worker_active.labels(worker_id=worker.worker_id)
        active.set(worker.active_requests)
        metrics.worker_queue_wait.labels(worker_id=worker.worker_id).observe(wait_seconds)

        cleanup = ExitStack()

        def release() -> None:
            worker.release()
            cleanup.close()
            active.set(worker.active_requests)
            metrics.turn_duration.observe(time.perf_counter() - started)

        handed_off = False
        try:
            if await http_request.is_disconnected():
                raise asyncio.CancelledError
            session_history = app.state.sessions.history(session_id)
            include_video = not session_history
            visual_tokens = None
            local_tokens = 0
            focus = focus_metrics = None
            manager = app.state.context_managers[worker.worker_id]
            source_path = video_path
            if sampler is not None and include_video:
                video_path, _ = await sampler.prepare(source_path)

            clips, details = [], []
            focus_source = None
            if use_memory:
                try:
                    focus_source, clips, details = await clip_cache.prepare(
                        source_path, session_id, request.question, session.focus_windows,
                        session.focus_active, request.focus_mode, local_budget, sampler, cleanup,
                    )
                except OSError as exc:
                    raise VideoProbeError("无法读取或创建局部视频。") from exc
                focus = as_clips(clips) or None
                focus_metrics = details[0] if len(details) == 1 else None
            elif sampler and local_budget and request.focus_mode != "global":
                focus, focus_metrics = await extract_focus(
                    source_path, request.question, local_budget, cleanup, sampler
                )
                details = [focus_metrics] if focus_metrics else []

            pair_options = {"pair_first": True} if len(clips) == 2 and prefix_mode != "disabled" else {}

            async def count_prompt(messages: list[WorkerMessage]) -> PromptCount:
                nonlocal video_path, visual_tokens, local_tokens

                async def measure() -> PromptCount:
                    count = await worker.client.tokenize(
                        messages, model=session.model, question=request.question,
                        video_path=str(video_path), include_video=include_video, focus=focus,
                        **pair_options,
                    )
                    if sampler and len(count.video_counts) != 1 + len(details):
                        raise TokenizeError("unexpected number of video inputs in /tokenize")
                    return count

                result = await measure()
                # Count every local span separately, even with two comparison videos.
                local_tokens = sum(result.video_counts[1:])
                for detail, n in zip(details, result.video_counts[1:]):
                    detail.video_tokens = n
                if local_tokens > local_budget:
                    raise ContextBudgetExceeded("local clip exceeds the visual token budget")
                if include_video and sampler and result.video_tokens:
                    limit = min(manager.max_model_len, result.max_model_len or manager.max_model_len)
                    text = result.count - result.video_tokens
                    available = limit - manager.safety_margin_tokens - request.max_tokens - text
                    target = min(sampler.budget, available - local_tokens)
                    if result.video_counts[0] > target:
                        smaller = target // 256 * 256
                        if smaller < 256:
                            raise ContextBudgetExceeded("insufficient space for video and question")
                        video_path, _ = await sampler.prepare(source_path, budget=smaller)
                        result = await measure()
                        if result.video_counts[0] > target or result.video_counts[1:] != [d.video_tokens for d in details]:
                            raise ContextBudgetExceeded("video remains above the visual token budget")
                if sampler and result.video_counts[0] > sampler.budget:
                    raise ContextBudgetExceeded("global video exceeds the visual token budget")
                visual_tokens = result.video_tokens
                return result

            prepared_context = await manager.prepare(
                history=session_history,
                question=request.question,
                include_video=include_video,
                max_tokens=request.max_tokens,
                count_prompt=count_prompt if isinstance(worker, RealVLLMWorker) else None,
            )
            request_history = prepared_context.history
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
            handed_off = True
        except (ContextBudgetExceeded, TokenizeError, VideoProbeError, VideoValidationError) as exc:
            code = 502 if isinstance(exc, TokenizeError) else 413
            if isinstance(exc, VideoProbeError):
                code = 422
            app.state.sessions.mark_error(session_id, str(exc))
            metrics.session_errors.inc()
            metrics.record_http("/v1/sessions/{session_id}/turns", code)
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        except asyncio.CancelledError:
            app.state.sessions.mark_cancelled(session_id)
            metrics.sse_disconnects.inc()
            raise
        finally:
            if not handed_off:
                release()

        terminal = False

        async def event_stream() -> AsyncIterator[str]:
            nonlocal terminal
            try:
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
                admission = app.state.admission.get(worker.worker_id)
                decision = None
                if admission:
                    decision = await admission.admit(
                        request_id, prepared_context.preflight_prompt_tokens, bool(request_history),
                        session=session_id, blocks=prepared_context.prefix_blocks,
                        max_output=request.max_tokens,
                    )
                    # Also runs if ASGI fails while sending a yielded event.
                    cleanup.callback(admission.finish, request_id)
                    metrics.admission_wait.labels(worker.worker_id, decision.reason).observe(
                        decision.wait_ms / 1000
                    )
                    if await http_request.is_disconnected():
                        raise asyncio.CancelledError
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
                    history=request_history,
                    **({"focus": focus} if focus else {}),
                    **pair_options,
                )
                first_ms = None
                tokens = generation.tokens(getattr(worker, "token_delay_seconds", 0.0))
                async with aclosing(tokens):
                    async for token in tokens:
                        if await http_request.is_disconnected():
                            raise asyncio.CancelledError
                        if first_ms is None and token:
                            if admission:
                                admission.first_text(request_id)
                            first_ms = (time.perf_counter() - received) * 1000
                        yield _sse("token", TokenEvent(text=token))
                if await http_request.is_disconnected():
                    raise asyncio.CancelledError
                if not generation.text.strip():
                    raise RuntimeError("Worker returned no answer")
                if admission:
                    admission.finish(request_id)
                generation_metrics = generation.metrics
                if generation_metrics is None:
                    generation_metrics = TurnMetrics(request_id=request_id)
                timing = generation_metrics.timing
                if decision:
                    timing.admission_wait_ms = decision.wait_ms
                    timing.admission_reason = decision.reason
                count = generation_metrics.usage.completion_tokens
                if timing.decode_ms is not None and count is not None and count > 1:
                    timing.tpot_ms = timing.decode_ms / (count - 1)
                timing.ttft_ms = first_ms
                timing.total_ms = (time.perf_counter() - received) * 1000
                timing.queue_ms = wait_seconds * 1000
                timing.session_queue_ms = session_wait_ms
                if timing.engine_queue_ms is not None:
                    timing.foreground_queue_ms = (
                        session_wait_ms + wait_seconds * 1000 + timing.engine_queue_ms
                        + (timing.admission_wait_ms or 0.0)
                    )
                if isinstance(worker, RealVLLMWorker):
                    generation_metrics.usage.video_tokens = visual_tokens
                    if visual_tokens is not None:
                        generation_metrics.usage.global_video_tokens = visual_tokens - local_tokens
                        generation_metrics.usage.local_video_tokens = local_tokens
                    generation_metrics.focus = focus_metrics
                    generation_metrics.focus_source = focus_source
                    generation_metrics.focus_clips = details
                generation_metrics.context = build_context_metrics(
                    prepared=prepared_context,
                    prompt_tokens=generation_metrics.usage.prompt_tokens,
                    max_tokens=request.max_tokens,
                )
                if decision and decision.ticket:
                    ticket = decision.ticket
                    cache = generation_metrics.cache
                    prompt = generation_metrics.usage.prompt_tokens
                    hit = cache.prefix_hit_tokens if cache.attribution == "vllm_request_usage" else None
                    admission.ledger.complete(ticket, prompt, hit, count)
                    cache.predicted_cached_tokens = ticket.hit
                    cache.predicted_prefill_tokens = ticket.remaining
                    cache.prediction_source = ticket.source
                    cache.fast_path = decision.fast
                    if hit is not None and prompt is not None:
                        cache.actual_prefill_tokens = prompt - hit
                        cache.prediction_error_tokens = ticket.remaining - (prompt - hit)
                        metrics.prefill_error.labels(
                            worker.worker_id, ticket.source, str(decision.fast).lower()
                        ).observe(abs(cache.prediction_error_tokens))
                yield _sse("metrics", MetricsEvent(metrics=generation_metrics))
                if await http_request.is_disconnected():
                    raise asyncio.CancelledError
                yield _sse("done", DoneEvent(turn_id=turn_id))
            except Exception:
                # Do not forward worker payloads, exception text or local paths.
                message = "Worker did not return a complete answer. Please retry."
                terminal = True
                app.state.sessions.mark_error(session_id, message)
                metrics.session_errors.inc()
                metrics.turns.labels(outcome="error").inc()
                metrics.record_http("/v1/sessions/{session_id}/turns", 500)
                yield _sse("error", ErrorEvent(code="worker_error", message=message))
            else:
                # ASGI accepted done. Commit once, still holding the session lock.
                terminal = True
                app.state.sessions.mark_success(
                    session_id,
                    question=request.question,
                    answer=generation.text,
                    user_content=stored_user_content,
                    history_base=request_history,
                    focus_windows=[e.key.window for e in clips],
                )
                if use_memory:
                    # Publish only after a successful turn. Store no file paths in history.
                    clip_cache.commit(clips)
                    for clip in clips:
                        window = clip.key.window
                        session.focus_windows = [w for w in session.focus_windows if w != window][-1:] + [window]
                    session.focus_active = bool(clips)
                if policy and candidate and session.worker_id == worker.worker_id:
                    same = policy.finish(candidate, [e.key.window for e in clips], received)
                    metrics.comparison_feedback.labels(
                        worker.worker_id, "compared" if same else "other"
                    ).inc()
                metrics.turns.labels(outcome="success").inc()
                metrics.record_http("/v1/sessions/{session_id}/turns", 200)
                if (speculate and focus_source == "timestamp"
                        and len(session.focus_windows) == 2 and len(clips) == 1
                        and details[0].cache_status == "miss"):
                    warmer.schedule(worker, session, turn_number, clips[0].key,
                                    manager.max_model_len, sampler.budget)

        def finish_turn() -> None:
            try:
                release()
                if not terminal:
                    app.state.sessions.mark_cancelled(session_id)
                    metrics.sse_disconnects.inc()
                    metrics.turns.labels(outcome="cancelled").inc()
                    metrics.record_http("/v1/sessions/{session_id}/turns", 499)
            finally:
                gate.release()

        return _TurnStream(event_stream(), finish_turn)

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
            state = app.state.sessions.get(session_id)
            # Finish the active stream before removing history or leased media.
            async with state.turn_lock:
                session = app.state.sessions.delete(session_id)
            await warmer.clear(session_id)
            for ledger in warmer.ledgers.values():
                ledger.entries.pop(session_id, None)
            await clip_cache.clear(session_id)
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
            "ffmpeg": sampler is None or shutil.which("ffmpeg") is not None,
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

    # Optionally serve the built console on the same origin as the API.
    if frontend_dist := os.getenv("VIDEOQA_FRONTEND_DIST"):
        app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="console")

    return app


app = create_app(os.getenv("VIDEOQA_CONFIG"))
