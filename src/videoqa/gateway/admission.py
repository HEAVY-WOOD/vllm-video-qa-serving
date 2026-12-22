"""Bounded per-worker admission immediately before foreground HTTP generation."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from videoqa.gateway.prefix import PrefixLedger, Ticket


@dataclass(frozen=True)
class Decision:
    wait_ms: float
    reason: str
    ticket: Ticket | None = None
    fast: bool = False


class PrefillAdmission:
    """Single event loop. Mutations are synchronous, including abort cleanup.

    Protect an admitted follow-up from its submission until the first visible
    text, then protect any decoding stream. Independent initial prefills may
    still batch. Prompt length is a conservative proxy, never observed APC.
    """

    def __init__(self, mode: str = "continuous", long_tokens: int = 2048,
                 max_wait_ms: int = 1600, protect_initial: bool = False,
                 *, cache_capacity: int = 28672, cache_ttl: int = 30,
                 fast_tokens: int = 256) -> None:
        if mode not in ("continuous", "decode_aware", "cache_aware"):
            raise ValueError("invalid prefill_admission")
        if type(long_tokens) is not int or long_tokens < 1:
            raise ValueError("long_prefill_tokens must be positive")
        if type(max_wait_ms) is not int or max_wait_ms < 1:
            raise ValueError("max_prefill_wait_ms must be positive")
        if type(protect_initial) is not bool:
            raise ValueError("protect_initial_prefill must be boolean")
        self.ledger = None
        if mode == "cache_aware":
            if type(fast_tokens) is not int or not 0 < fast_tokens < long_tokens:
                raise ValueError("fast_prefill_tokens must be below long_prefill_tokens")
            self.ledger = PrefixLedger(cache_capacity, cache_ttl)
        self.fast_tokens = fast_tokens
        self.protect_initial = protect_initial or self.ledger is not None
        self.mode = mode
        self.long_tokens = long_tokens
        self.max_wait_ms = max_wait_ms
        self.prefilling: dict[str, bool] = {}
        self.decoding: set[str] = set()
        self.waiting: set[str] = set()
        self._changed = asyncio.Event()

    def _notify(self) -> None:
        event = self._changed
        self._changed = asyncio.Event()
        event.set()

    async def admit(self, rid: str, prompt_tokens: int, followup: bool, *,
                    session: str = "", blocks: tuple[bytes, ...] = (),
                    max_output: int = 0) -> Decision:
        if self.mode == "continuous":
            return Decision(0.0, "continuous")
        if rid in self.waiting or rid in self.prefilling or rid in self.decoding:
            raise ValueError("duplicate request")
        start = time.perf_counter()
        deadline = start + self.max_wait_ms / 1000
        cause = ""
        reason = "short" if prompt_tokens < self.long_tokens else "clear"
        self.waiting.add(rid)
        ticket = None
        fast = False
        try:
            while True:
                busy = self.decoding or any(self.prefilling.values())
                if self.ledger:
                    # Re-evaluate after every wakeup. No suspension between
                    # final prediction, reservation and registering this job.
                    ticket = self.ledger.estimate(session, blocks, prompt_tokens)
                    light = ticket.hit > 0 and ticket.remaining <= self.fast_tokens
                    if busy and light and not self.prefilling and time.perf_counter() < deadline:
                        reason, fast = "cached_decode", True
                        break
                    short = prompt_tokens <= self.fast_tokens
                else:
                    short = prompt_tokens < self.long_tokens
                if not busy or short:
                    reason = "after_" + cause if cause else ("short" if short else "clear")
                    break
                if busy:
                    cause = cause or ("decode" if self.decoding else "prefill")
                    remaining = deadline - time.perf_counter()
                    if remaining <= 0:
                        reason = "deadline"
                        break
                    try:
                        await asyncio.wait_for(self._changed.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        continue
            if self.ledger:
                self.ledger.reserve(ticket, max_output)
            self.prefilling[rid] = bool(self.ledger) or followup or (
                self.protect_initial and prompt_tokens >= self.long_tokens
            )
            return Decision((time.perf_counter() - start) * 1000 if cause else 0.0,
                            reason, ticket, fast)
        finally:
            self.waiting.discard(rid)

    def first_text(self, rid: str) -> None:
        if rid in self.prefilling:
            del self.prefilling[rid]
            self.decoding.add(rid)
            if self.ledger:
                self._notify()

    def finish(self, rid: str) -> None:
        if rid in self.prefilling or rid in self.decoding:
            self.prefilling.pop(rid, None)
            self.decoding.discard(rid)
            self._notify()
