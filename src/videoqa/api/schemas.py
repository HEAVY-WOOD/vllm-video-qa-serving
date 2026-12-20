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


class VideoUploadResponse(APIModel):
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
    question: str = Field(min_length=1, max_length=16_384)
    max_tokens: int = Field(default=256, ge=1, le=4096)
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    stream: bool = True


class UsageMetrics(APIModel):
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    video_tokens: int | None = Field(default=None, ge=0)


class CacheMetrics(APIModel):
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


class TimingMetrics(APIModel):
    queue_ms: float | None = Field(default=None, ge=0.0)
    prefill_ms: float | None = Field(default=None, ge=0.0)
    decode_ms: float | None = Field(default=None, ge=0.0)
    total_ms: float | None = Field(default=None, ge=0.0)


class TurnMetrics(APIModel):
    request_id: str | None = None
    usage: UsageMetrics = Field(default_factory=UsageMetrics)
    cache: CacheMetrics = Field(default_factory=CacheMetrics)
    timing: TimingMetrics = Field(default_factory=TimingMetrics)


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
