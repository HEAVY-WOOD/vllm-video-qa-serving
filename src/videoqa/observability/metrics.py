"""Small per-application Prometheus registry."""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest


class GatewayMetrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.http_requests = Counter(
            "videoqa_http_requests_total",
            "Gateway HTTP requests observed",
            ["path", "status"],
            registry=self.registry,
        )
        self.comparison_kv = Counter(
            "videoqa_comparison_kv_total",
            "Background pair prefix attempts. Completion does not guarantee a later APC hit.",
            ["worker_id", "outcome"], registry=self.registry,
        )
        self.comparison_stage = Histogram(
            "videoqa_comparison_stage_seconds",
            "Background slot hold time per submitted comparison request",
            ["worker_id", "stage"], registry=self.registry,
        )
        self.comparison_feedback = Counter(
            "videoqa_comparison_feedback_total",
            "Resolved next-turn intent, including skipped speculative candidates",
            ["worker_id", "outcome"], registry=self.registry,
        )
        self.comparison_score = Gauge(
            "videoqa_comparison_score_seconds",
            "Most recent expected speculative benefit after costs",
            ["worker_id"], registry=self.registry,
        )
        self.comparison_kv_seconds = Histogram(
            "videoqa_comparison_kv_seconds",
            "Comparison prefix preparation after the idle delay, including preflight",
            ["worker_id"], registry=self.registry,
        )
        self.turns = Counter(
            "videoqa_turns_total",
            "Streaming turn outcomes",
            ["outcome"],
            registry=self.registry,
        )
        self.sse_disconnects = Counter(
            "videoqa_sse_disconnects_total",
            "SSE streams cancelled by the client",
            registry=self.registry,
        )
        self.session_errors = Counter(
            "videoqa_session_errors_total",
            "Turn failures recorded on sessions",
            registry=self.registry,
        )
        self.worker_active = Gauge(
            "videoqa_worker_active_requests",
            "Current requests holding a worker slot",
            ["worker_id"],
            registry=self.registry,
        )
        self.worker_queue_wait = Histogram(
            "videoqa_worker_queue_wait_seconds",
            "Time spent waiting for a worker concurrency slot",
            ["worker_id"],
            registry=self.registry,
        )
        self.admission_wait = Histogram(
            "videoqa_prefill_admission_seconds",
            "Foreground wait after prompt preparation, before generation",
            ["worker_id", "reason"], registry=self.registry,
        )
        self.prefill_error = Histogram(
            "videoqa_prefill_absolute_error_tokens",
            "Absolute residual prefill prediction error on native APC usage",
            ["worker_id", "source", "fast"], registry=self.registry,
            buckets=(0, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192),
        )
        self.turn_duration = Histogram(
            "videoqa_turn_duration_seconds",
            "End-to-end turn stream duration",
            registry=self.registry,
        )

    def record_http(self, path: str, status: int | str) -> None:
        self.http_requests.labels(path=path, status=str(status)).inc()

    def exposition(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
