# API contract

第四阶段完善了 mock 网关的并发、恢复、断连和基础指标。当前 worker 仍然是进程内 mock，不构造 vLLM engine，也不连接真实 vLLM worker。

## Endpoints

| Method | Path | Request | Response |
|---|---|---|---|
| POST | /v1/videos | multipart `file` | `VideoUploadResponse` |
| POST | /v1/sessions | `SessionCreateRequest` | `SessionCreateResponse` |
| POST | /v1/sessions/{session_id}/turns | `TurnRequest` | SSE |
| GET | /v1/sessions/{session_id} | none | `SessionResponse` |
| DELETE | /v1/sessions/{session_id} | none | deletion result |
| GET | /healthz | none | `HealthResponse` |
| GET | /readyz | none | `HealthResponse` |
| GET | /metrics | none | Prometheus text |

## Mock worker concurrency

每个 worker 使用 `routing.max_concurrent_requests_per_worker` 配置的 semaphore。超出并发上限的 turn 在 worker 槽位前排队，释放发生在 SSE 正常完成、异常或取消的 finally 路径。

## Session recovery

worker 异常会发送 `error` 事件，并把 session 标记为 `error`。下一次 turn 允许重试，session 会自动回到 `active`，同时增加 `recovery_count`。

客户端取消 SSE 不会把 session 标记为错误。会话保留为 active，并增加 `cancelled_count`。worker 槽位会在取消路径释放。

## Prometheus metrics

- `videoqa_http_requests_total{path,status}`
- `videoqa_turns_total{outcome}`
- `videoqa_sse_disconnects_total`
- `videoqa_session_errors_total`
- `videoqa_worker_active_requests{worker_id}`
- `videoqa_worker_queue_wait_seconds{worker_id}`
- `videoqa_turn_duration_seconds`

每个 FastAPI app 使用独立 `CollectorRegistry`，便于测试和后续多实例封装。

当前 `/readyz` 在 mock worker ready 时返回 200，并在 detail 中标记 `worker_mode=mock`。这不代表真实 vLLM worker 或模型已经加载。

## APC and multimodal cache fields

Real worker SSE metrics expose prefix cache differences scraped from vLLM `/metrics`.

- `prefix_hit_tokens` and `prefix_hit_ratio` describe local KV prefix reuse.
- `mm_cache_queries` and `mm_cache_hits` describe multimodal cache item reuse.
- `video_prefix_end` and `encoder_recompute` remain nullable until vLLM exposes a direct per-request encoder boundary.
