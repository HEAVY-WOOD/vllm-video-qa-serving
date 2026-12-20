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


class WorkerGenerateRequest(WorkerModel):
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


class WorkerUsage(WorkerModel):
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
