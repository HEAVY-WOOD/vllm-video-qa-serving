# Architecture

```mermaid
flowchart LR
    C[Client\nHTTP + SSE] --> G[Gateway\nFastAPI :8000]
    G --> U[VideoStorage\nffprobe metadata]
    G --> S[SessionRegistry\nround-robin create\naffinity on turns]
    G --> H[HealthMonitor\n/health polling]
    G --> Q[Per-worker semaphore\nmax_concurrent_requests_per_worker]
    Q --> W0[RealVLLMWorker\nworker-0]
    Q --> W1[RealVLLMWorker\nworker-1]
    W0 --> V0[vLLM OpenAI API\n:8101 / GPU0]
    W1 --> V1[vLLM OpenAI API\n:8102 / GPU1]
    V0 --> M0[Qwen2.5-VL-7B\nPrefix + MM cache]
    V1 --> M1[Qwen2.5-VL-7B\nPrefix + MM cache]
    V0 -. metrics counter delta .-> O[APC / MM cache observation\nPrometheus + SSE metrics]
    V1 -. metrics counter delta .-> O
    H -. unhealthy assigned worker .-> S
    S -. bounded spillover .-> W0
    S -. bounded spillover .-> W1
```

## Request path

1. The client uploads a video. The gateway stores it and runs `ffprobe`.
2. Session creation assigns a worker in round-robin order.
3. Each turn polls health and keeps the session's worker affinity while that worker is healthy.
4. If the assigned worker is unavailable, the registry reassigns the session once to another ready worker.
5. The adapter sends an OpenAI-compatible request to vLLM and forwards token deltas as SSE.
6. The adapter samples the selected worker's Prometheus counters before and after the request and reports the delta with an explicit attribution label.

The two vLLM processes do not share KV cache or multimodal encoder cache. A failover therefore trades availability for cache locality and may require re-warming.
