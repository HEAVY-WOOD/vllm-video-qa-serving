"""Opportunistic APC population without predicting a user's actual question."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import ExitStack
from dataclasses import replace

from videoqa.gateway.prefill_policy import PrefillPolicy
from videoqa.gateway.session_registry import SessionState
from videoqa.observability.metrics import GatewayMetrics
from videoqa.video.memory import ClipCache, Key, as_clips
from videoqa.worker.protocol import WorkerGenerateRequest
from videoqa.worker.runtime import RealVLLMWorker

logger = logging.getLogger(__name__)


class ComparisonWarmer:
    """One attempt per worker, no backlog. Never commit the synthetic reply."""

    def __init__(self, cache: ClipCache, metrics: GatewayMetrics, margin: int,
                 *, cost_aware: bool = False, preemptible: bool = False):
        if cost_aware and preemptible:
            raise ValueError("select one comparison policy")
        self.ledgers = {}
        self.preemptible = preemptible
        self.cost_aware = cost_aware
        self.policies: dict[str, PrefillPolicy] = {}
        self.cache = cache
        self.metrics = metrics
        self.margin = margin
        self.jobs: dict[str, tuple[str, asyncio.Task]] = {}
        self.delay = 0.1
        self.timeout = 5.0

    def schedule(self, worker: RealVLLMWorker, session: SessionState, turn: int,
                 key: Key, limit: int, global_budget: int) -> None:
        wid = worker.worker_id
        epoch = worker.foreground_epoch if self.preemptible else None
        if self.cost_aware and session.turn_count == turn and session.status == "active":
            if wid not in self.policies:
                self.policies[wid] = PrefillPolicy()
            self.policies[wid].track(key.session, turn, session.focus_windows,
                                     time.perf_counter(), self.delay)
        if wid in self.jobs:
            self.metrics.comparison_kv.labels(wid, "busy").inc()
            return
        keys = [replace(key, window=w, budget=key.budget // 2) for w in session.focus_windows]

        def current() -> bool:
            return (session.turn_count == turn and session.worker_id == wid
                    and session.session_id == key.session and session.status == "active")

        async def run() -> None:
            outcome = "cancelled"
            try:
                await asyncio.sleep(self.delay)
                with self.metrics.comparison_kv_seconds.labels(wid).time():
                    attempt = asyncio.create_task(
                        self._attempt(worker, session, keys, current, limit, global_budget, epoch),
                        name="comparison-kv",
                    )
                    outcome = await asyncio.wait_for(attempt, timeout=self.timeout)
            except asyncio.TimeoutError:
                outcome = "timeout"
            except Exception:
                outcome = "failed"
                logger.warning("Comparison KV warmup failed on %s", wid, exc_info=True)
            finally:
                self.metrics.comparison_kv.labels(wid, outcome).inc()

        task = asyncio.create_task(run(), name="comparison-kv-delay")
        self.jobs[wid] = (key.session, task)
        task.add_done_callback(lambda _: self.jobs.pop(wid, None))

    async def _attempt(self, worker, session, keys, current, limit, global_budget, epoch=None) -> str:
        if not current() or len(keys) != 2 or keys[0] == keys[1]:
            return "stale"
        policy = self.policies.get(worker.worker_id)
        started = time.perf_counter()
        if not worker.idle_for_prefill():
            return "busy"
        if policy:
            snapshot = await worker.client.idle_kv_capacity()
            if snapshot is None:
                return "unavailable"
            if not current() or session.session_id not in policy.pending:
                return "stale"
            decision = policy.decide(session.session_id, self.delay, sum(k.budget for k in keys),
                                     *snapshot, limit)
            self.metrics.comparison_score.labels(worker.worker_id).set(decision.score_seconds)
            if decision.reason != "admit":
                return decision.reason
        elif not await worker.client.idle_for_prefill():
            return "busy"
        with ExitStack() as lease:
            # Never start new transcodes or hold a foreground slot waiting for files.
            entries = [self.cache.find(key, lease) for key in keys]
            if any(entry is None for entry in entries):
                return "missing"
            if not current() or not worker.idle_for_prefill():
                return "stale"
            history = list(session.history)
            prompt = dict(
                model=session.model, question="。", video_path=str(keys[0].source),
                include_video=False, focus=as_clips(entries), pair_first=True,
            )
            stages = ("first", "pair") if self.preemptible else ("full",)
            for stage in stages:
                if stage == "pair":
                    # Process arrivals already queued on the event loop after release.
                    await asyncio.sleep(0)
                partial = stage == "first"
                stage_prompt = dict(prompt, first_clip_only=True) if partial else prompt
                stale = "yielded" if stage == "pair" else "stale"

                def available() -> bool:
                    return (current() and worker.idle_for_prefill()
                            and (epoch is None or worker.foreground_epoch == epoch))

                if not available():
                    return stale
                count = await worker.client.tokenize(history, **stage_prompt)
                expected = keys[:1] if partial else keys
                if (len(count.video_counts) != 1 + len(expected)
                        or count.video_counts[0] > global_budget
                        or any(n > k.budget for n, k in zip(count.video_counts[1:], expected))
                        or count.count + self.margin + 1 > min(limit, count.max_model_len or limit)):
                    return "budget"
                if not available():
                    return stale
                if not await worker.client.idle_for_prefill():
                    return "busy"
                # No suspension between this last check and the uncontended acquire.
                if not available():
                    return stale
                await worker.acquire(background=True)
                try:
                    ledger = self.ledgers.get(worker.worker_id)
                    if ledger:
                        ticket = ledger.estimate(session.session_id, count.prefix_blocks, count.count)
                        ledger.reserve(ticket, 1)
                    suffix = "" if stage == "full" else f"_{stage}"
                    with self.metrics.comparison_stage.labels(worker.worker_id, stage).time():
                        result = await worker.client.generate(WorkerGenerateRequest(
                            request_id=f"{session.session_id}:prefix_{session.turn_count}{suffix}",
                            session_id=session.session_id, turn_id="prefix", history=history,
                            max_tokens=1, temperature=0, stream=False, **stage_prompt,
                        ))
                    if ledger:
                        ledger.complete(ticket, result.usage.prompt_tokens,
                                        result.usage.cached_tokens, result.usage.completion_tokens)
                    if result.usage.prompt_tokens != count.count:
                        return "mismatch"
                finally:
                    worker.release()
            if policy:
                policy.completed(time.perf_counter() - started)
            return "completed"

    async def clear(self, session: str | None = None, *, abandon: bool = False) -> None:
        for wid, policy in self.policies.items():
            if session is None:
                policy.pending.clear()
            elif abandon:
                policy.pending.pop(session, None)
            elif policy.close(session, time.perf_counter()):
                self.metrics.comparison_feedback.labels(wid, "ended").inc()
        tasks = [task for owner, task in self.jobs.values() if session is None or owner == session]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
