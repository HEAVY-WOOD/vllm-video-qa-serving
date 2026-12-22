"""Online admission for speculative comparison KV. All updates run on the gateway loop."""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from statistics import mean

from videoqa.video.memory import Window


@dataclass
class Candidate:
    turn: int
    pair: tuple[Window, ...]
    start: float
    ready: float
    blocking: float = 0.0


@dataclass(frozen=True)
class Feedback:
    compared: bool
    gap: float
    blocking: float


@dataclass(frozen=True)
class Decision:
    session: str
    reason: str
    observations: int
    probability: float
    estimated_seconds: float
    saved_seconds: float
    waste_seconds: float
    blocking_seconds: float
    kv_fraction: float
    score_seconds: float


class PrefillPolicy:
    """Bounded, worker-local history. No question strings or future arrival labels."""

    horizon = 60.0
    max_pending = 128

    def __init__(self) -> None:
        self.pending: OrderedDict[str, Candidate] = OrderedDict()
        self.history: deque[Feedback] = deque(maxlen=32)
        self.cost = 0.90  # Previous single-slot measurements, including tokenization.

    def _expire(self, now: float) -> None:
        while self.pending and now - next(iter(self.pending.values())).start > self.horizon:
            self.pending.popitem(last=False)  # Censored, no assumption about intent.

    def track(self, sid: str, turn: int, pair: list[Window], now: float, delay: float) -> None:
        self._expire(now)
        self.pending.pop(sid, None)
        self.pending[sid] = Candidate(turn, tuple(pair), now, now + delay + self.cost)
        if len(self.pending) > self.max_pending:
            self.pending.popitem(last=False)

    def arrival(self, sid: str, turn: int, now: float) -> Candidate | None:
        """Called before waiting for the slot. Estimate rival cost even when skipped."""
        self._expire(now)
        own = self.pending.pop(sid, None)
        for item in self.pending.values():
            if item.start <= now < item.ready:
                item.blocking += min(self.cost, item.ready - now)
        if own and turn == own.turn + 1 and now >= own.start:
            return own
        return None

    def finish(self, item: Candidate, windows: list[Window], arrived: float) -> bool:
        same = tuple(windows) == item.pair
        self.history.append(Feedback(same, max(0.0, arrived - item.start), item.blocking))
        return same

    def close(self, sid: str, now: float) -> bool:
        self._expire(now)
        item = self.pending.pop(sid, None)
        if item is None:
            return False
        self.history.append(Feedback(False, 0.0, item.blocking))
        return True

    def completed(self, duration: float) -> None:
        self.cost = 0.8 * self.cost + 0.2 * min(5.0, max(0.05, duration))

    def decide(self, sid: str, delay: float, local_tokens: int, capacity: int,
               usage: float, limit: int) -> Decision:
        """Seconds-equivalent policy, not a prediction of end-to-end latency."""
        gaps = [x.gap for x in self.history if x.compared]
        p = (1 + len(gaps)) / (2 + len(self.history))
        cost = self.cost
        # Earlier paired measurements saved about 0.75 s for 0.90 s of work.
        gain = cost * (5 / 6)
        waits = [min(cost, max(0.0, delay + cost - gap)) for gap in gaps]
        wait = mean(waits) if waits else 0.0
        saved = p * (gain - wait)
        waste = (1 - p) * cost
        # Weight users queued behind speculation even when aggregate TTFT falls.
        # A burst after a quiet period must not be diluted by the long window.
        rivals = [x.blocking for x in self.history]
        risk = max(mean(rivals), mean(rivals[-2:])) if rivals else 0.0
        blocking = 0.25 * p * wait + risk
        free = capacity * (1 - usage)
        fraction = min(1.0, (local_tokens + 128) / max(1, free))
        score = saved - waste - blocking - cost * fraction
        reason = "admit"
        if free < limit:
            reason = "capacity"
        elif score <= 0:
            reason = "contention" if blocking and score + blocking > 0 else "low_value"
        return Decision(sid, reason, len(self.history), p, cost, saved, waste,
                        blocking, fraction, score)
