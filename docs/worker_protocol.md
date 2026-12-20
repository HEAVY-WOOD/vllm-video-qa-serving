# Real vLLM worker protocol

第六阶段已完成单 worker real mode 到 session route 的代码接入。默认配置仍是：

```yaml
worker_mode: mock
```

## Configured switch

将 `worker_mode` 改为 `real` 时：

- 必须只配置一个 worker
- 网关构造 `RealVLLMWorker`
- 网关不会启动子进程
- `/readyz` 会轮询 worker 的 `health_path`
- 健康检查通过后 session turn 才会发送 completion 请求

真实 worker 的启动仍由后续显式运维步骤负责。

## Health polling

`WorkerHealthMonitor.poll_once()` 在 `/readyz` 和 turn 请求前执行一次。

2xx 健康响应会把 worker 标记为 ready。网络异常或非 2xx 响应会把 worker 标记为 unavailable。健康端点响应本身不会被假设为模型已加载，除非响应 JSON 明确包含 `model_loaded` 布尔字段。

## Session route and history

real mode 的 session route 将当前请求和进程内 session history 转换为 `POST /v1/chat/completions`。每轮成功后会记录一条 user message 和一条 assistant message，下一轮会携带这些历史消息。

当前每一轮仍会附带视频 URL，以保证真实模型能看到视频。视频只注入一次并依赖 APC 的策略将在后续阶段单独验证。

completion 响应归一化成 gateway SSE：

- `meta`
- `token`
- `metrics`
- `done`

当前 real adapter 使用 `stream=false`，因此 completion 文本作为一个 token chunk 输出。后续阶段再接入真实 OpenAI SSE 流式解析。
