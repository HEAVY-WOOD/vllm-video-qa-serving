"""Public API schemas.

These models define the first-stage contract. They do not start a server or
invoke a model.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoStatus(str, Enum):
    READY = "ready"
    INVALID = "invalid"


class VideoSampling(APIModel):
    frames: int
    width: int
    height: int
    estimated_video_tokens: int
    visual_budget: int
    processing_ms: float = 0.0


class VideoUploadResponse(APIModel):
    sampling: VideoSampling | None = None
    video_id: str
    path: str
    filename: str
    size_bytes: int = Field(ge=0)
    duration_ms: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps: float = Field(gt=0)
    codec: str
    status: VideoStatus


class SessionCreateRequest(APIModel):
    video_id: str
    model: str = "qwen2.5-vl-7b-instruct"


class SessionCreateResponse(APIModel):
    session_id: str
    video_id: str
    model: str
    worker_id: str | None = None
    turn_count: int = Field(default=0, ge=0)
    status: Literal["created", "active", "error"] = "created"


class TurnRequest(APIModel):
    focus_mode: Literal["auto", "global", "last", "compare"] = "auto"
    question: str = Field(min_length=1, max_length=16_384)
    max_tokens: int = Field(default=256, ge=1, le=4096)
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    stream: bool = True


class UsageMetrics(APIModel):
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    video_tokens: int | None = Field(default=None, ge=0)
    global_video_tokens: int | None = Field(default=None, ge=0)
    local_video_tokens: int | None = Field(default=None, ge=0)


class CacheMetrics(APIModel):
    predicted_cached_tokens: int | None = Field(default=None, ge=0)
    predicted_prefill_tokens: int | None = Field(default=None, ge=0)
    prediction_source: str | None = None
    actual_prefill_tokens: int | None = Field(default=None, ge=0)
    prediction_error_tokens: int | None = None
    fast_path: bool | None = None
    prefix_cache_queries: int | None = Field(default=None, ge=0)
    prefix_hit_tokens: int | None = Field(default=None, ge=0)
    prefix_hit_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    prefix_hit_end: int | None = Field(default=None, ge=0)
    video_prefix_end: int | None = Field(default=None, ge=0)
    mm_cache_queries: int | None = Field(default=None, ge=0)
    mm_cache_hits: int | None = Field(default=None, ge=0)
    mm_cache_hit_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    attribution: str | None = None
    encoder_recompute: bool | None = None


class ContextBudgetMetrics(APIModel):
    prompt_tokens: int | None = Field(default=None, ge=0)
    estimated_prompt_tokens: int | None = Field(default=None, ge=0)
    count_source: Literal["vllm_tokenize", "estimate"] = "estimate"
    original_prompt_tokens: int | None = Field(default=None, ge=0)
    preflight_prompt_tokens: int | None = Field(default=None, ge=0)
    prompt_budget: int | None = Field(default=None, ge=0)
    stripped_protected_text: bool = False
    max_tokens: int = Field(default=256, ge=1, le=4096)
    max_model_len: int = Field(default=8192, ge=1)
    remaining_tokens: int | None = Field(default=None, ge=0)
    history_messages: int = Field(default=0, ge=0)
    trimmed_messages: int = Field(default=0, ge=0)
    trimmed_turns: int = Field(default=0, ge=0)
    protected_video: bool = False
    status: Literal["ok", "trimmed", "overflow"] = "ok"


class TimingMetrics(APIModel):
    admission_wait_ms: float | None = Field(default=None, ge=0.0)
    admission_reason: str | None = None
    tpot_ms: float | None = Field(default=None, ge=0.0)
    foreground_queue_ms: float | None = Field(default=None, ge=0.0)
    engine_queue_ms: float | None = Field(default=None, ge=0.0)
    session_queue_ms: float | None = Field(default=None, ge=0.0)
    ttft_ms: float | None = Field(default=None, ge=0.0)
    queue_ms: float | None = Field(default=None, ge=0.0)
    prefill_ms: float | None = Field(default=None, ge=0.0)
    decode_ms: float | None = Field(default=None, ge=0.0)
    total_ms: float | None = Field(default=None, ge=0.0)


class FocusMetrics(APIModel):
    cache_status: Literal["hit", "prefetch", "wait", "resize", "miss", "off"] = "off"
    video_tokens: int | None = None
    start_ms: int
    end_ms: int
    frames: int
    width: int
    height: int
    processing_ms: float


class TurnMetrics(APIModel):
    worker_response_id: str | None = None
    focus_source: Literal["global", "timestamp", "followup", "previous", "compare"] | None = None
    focus_clips: list[FocusMetrics] = Field(default_factory=list)
    focus: FocusMetrics | None = None
    request_id: str | None = None
    usage: UsageMetrics = Field(default_factory=UsageMetrics)
    cache: CacheMetrics = Field(default_factory=CacheMetrics)
    timing: TimingMetrics = Field(default_factory=TimingMetrics)
    context: ContextBudgetMetrics = Field(default_factory=ContextBudgetMetrics)


class SessionTurnMeta(APIModel):
    session_id: str
    turn_id: str
    worker_id: str
    request_id: str
    metrics: TurnMetrics | None = None


class TokenEvent(APIModel):
    text: str


class MetricsEvent(APIModel):
    metrics: TurnMetrics


class DoneEvent(APIModel):
    turn_id: str


class ErrorEvent(APIModel):
    code: str
    message: str


class SessionResponse(APIModel):
    session_id: str
    video_id: str
    worker_id: str | None
    turn_count: int = Field(ge=0)
    last_request_at: datetime | None = None
    status: Literal["active", "error", "deleted"]
    last_error: str | None = None
    error_count: int = Field(default=0, ge=0)
    recovery_count: int = Field(default=0, ge=0)
    cancelled_count: int = Field(default=0, ge=0)


class HealthResponse(APIModel):
    status: Literal["ok", "degraded", "unavailable"]
    component: str
    detail: str | None = None
