"""Stable internal protocol between gateway and a real worker adapter."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class WorkerModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


WorkerContent = str | list[dict[str, Any]]


class WorkerMessage(WorkerModel):
    role: Literal["system", "user", "assistant"]
    content: WorkerContent
    focus_windows: list[tuple[int, int]] = Field(default_factory=list, exclude=True)


class FocusClip(WorkerModel):
    path: str
    start_ms: int
    end_ms: int


# A standalone clip is the original per-turn suffix. A list follows its first matching user turn.
FocusInput = FocusClip | list[FocusClip]


class WorkerGenerateRequest(WorkerModel):
    focus: FocusInput | None = None
    pair_first: bool = False
    first_clip_only: bool = False  # Internal comparison prefill checkpoint.
    request_id: str
    session_id: str
    turn_id: str
    model: str = "qwen2.5-vl-7b-instruct"
    video_path: str
    include_video: bool = True
    question: str = Field(min_length=1)
    history: list[WorkerMessage] = Field(default_factory=list)
    max_tokens: int = Field(default=256, ge=1, le=4096)
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    stream: bool = False


class PromptCount(BaseModel):
    """Prompt length and expanded video placeholder counts in input order."""

    count: int = Field(strict=True, gt=0)
    prefix_blocks: tuple[bytes, ...] = Field(default=(), exclude=True, repr=False)
    video_counts: list[int] = Field(default_factory=list)
    video_tokens: int | None = Field(default=None, strict=True, ge=0)
    max_model_len: int | None = Field(default=None, strict=True, gt=0)


class WorkerUsage(WorkerModel):
    response_id: str | None = None
    cached_tokens: int | None = Field(default=None, ge=0)
    engine_queue_ms: float | None = Field(default=None, ge=0)
    engine_prefill_ms: float | None = Field(default=None, ge=0)
    engine_decode_ms: float | None = Field(default=None, ge=0)
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class WorkerGenerationResponse(WorkerModel):
    request_id: str
    worker_id: str
    text: str
    usage: WorkerUsage = Field(default_factory=WorkerUsage)
    finish_reason: str | None = None


class WorkerHealthResponse(WorkerModel):
    worker_id: str
    status: Literal["ok", "unavailable"]
    detail: str | None = None
    model_loaded: bool | None = None
