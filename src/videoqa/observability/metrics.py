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
        self.turn_duration = Histogram(
            "videoqa_turn_duration_seconds",
            "End-to-end turn stream duration",
            registry=self.registry,
        )

    def record_http(self, path: str, status: int | str) -> None:
        self.http_requests.labels(path=path, status=str(status)).inc()

    def exposition(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
