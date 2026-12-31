"""In-memory session registry with worker affinity and recovery state."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from videoqa.worker.protocol import WorkerContent, WorkerMessage


@dataclass
class SessionState:
    session_id: str
    video_id: str
    model: str
    worker_id: str
    focus_windows: list[tuple[int, int]] = field(default_factory=list)
    focus_active: bool = False
    turn_count: int = 0
    last_request_at: datetime | None = None
    status: str = "active"
    turn_ids: list[str] = field(default_factory=list)
    history: list[WorkerMessage] = field(default_factory=list)
    last_error: str | None = None
    error_count: int = 0
    recovery_count: int = 0
    cancelled_count: int = 0
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)


class SessionNotFound(KeyError):
    pass


class SessionRegistry:
    def __init__(self, worker_ids: list[str]) -> None:
        if not worker_ids:
            raise ValueError("at least one worker id is required")
        self._worker_ids = list(worker_ids)
        self._next_worker = 0
        self._sessions: dict[str, SessionState] = {}

    def create(self, video_id: str, model: str) -> SessionState:
        worker_id = self._worker_ids[self._next_worker % len(self._worker_ids)]
        self._next_worker += 1
        session = SessionState(
            session_id=f"sess_{uuid4().hex}",
            video_id=video_id,
            model=model,
            worker_id=worker_id,
        )
        self._sessions[session.session_id] = session
        return session

    def get(self, session_id: str) -> SessionState:
        try:
            return self._sessions[session_id]
        except KeyError as exc:
            raise SessionNotFound(session_id) from exc

    def history(self, session_id: str) -> list[WorkerMessage]:
        return list(self.get(session_id).history)

    def reassign(self, session_id: str, worker_id: str) -> SessionState:
        session = self.get(session_id)
        if worker_id not in self._worker_ids:
            raise ValueError(f"unknown worker: {worker_id}")
        session.worker_id = worker_id
        session.recovery_count += 1
        return session

    def begin_turn(self, session_id: str) -> tuple[SessionState, str, int]:
        session = self.get(session_id)
        if session.status == "deleted":
            raise ValueError("session is deleted")
        if session.status == "error":
            session.status = "active"
            session.recovery_count += 1
        session.turn_count += 1
        turn_id = f"turn_{session.turn_count:04d}"
        session.turn_ids.append(turn_id)
        session.last_request_at = datetime.now(timezone.utc)
        return session, turn_id, session.turn_count

    def mark_success(
        self,
        session_id: str,
        *,
        question: str | None = None,
        answer: str | None = None,
        user_content: WorkerContent | None = None,
        history_base: list[WorkerMessage] | None = None,
        focus_windows: list[tuple[int, int]] | None = None,
    ) -> None:
        session = self.get(session_id)
        if answer is not None and not answer.strip():
            raise ValueError("Cannot commit a blank answer")
        session.status = "active"
        session.last_error = None
        if question is not None and answer is not None:
            if history_base is not None:
                session.history = list(history_base)
            session.history.extend(
                [
                    WorkerMessage(
                        role="user",
                        focus_windows=focus_windows or [],
                        content=user_content if user_content is not None else question,
                    ),
                    WorkerMessage(role="assistant", content=answer),
                ]
            )

    def mark_error(self, session_id: str, message: str) -> None:
        session = self.get(session_id)
        session.status = "error"
        session.last_error = message[:300]
        session.error_count += 1

    def mark_cancelled(self, session_id: str) -> None:
        session = self.get(session_id)
        session.status = "active"
        session.cancelled_count += 1

    def delete(self, session_id: str) -> SessionState:
        session = self.get(session_id)
        session.status = "deleted"
        return self._sessions.pop(session_id)
