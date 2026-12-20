# 第九阶段流式与请求级 APC 记录

## OpenAI SSE

真实 worker 的 /v1/chat/completions 现在使用 stream=true 和 stream_options.include_usage=true。

vLLM 返回的 data chunk 会被 adapter 解析为文本增量。Gateway 按增量发送 token 事件。最后的 usage chunk 用于 metrics，data: [DONE] 结束上游流。

## 请求级归因

每个 turn 生成 request_id，格式为 <session_id>:<turn_id>。该 ID 同时出现在 SSE meta 和 SSE metrics.request_id。

真实 worker 在请求前后抓取 vLLM /metrics，并计算单 worker、单并发条件下的差值：prefix_cache_queries_total、prefix_cache_hits_total、mm_cache_queries_total、mm_cache_hits_total。

SSE cache 字段包括 prefix_cache_queries、prefix_hit_tokens、prefix_hit_ratio、mm_cache_queries、mm_cache_hits、mm_cache_hit_ratio 和 attribution=worker_counter_delta_single_concurrency。

当前 worker 并发限制为 1，因此计数差可以归因到当前请求。并发放开后需要改为原生 request-level telemetry 或独立 trace 关联。

## 验证

真实网关验证通过，包含 vLLM delta token 逐条转发、usage chunk 解析、request ID 一致性、SSE done、APC 和 multimodal cache 观测。

离线 MockTransport 测试位于 tests/integration/test_worker_sse.py。
