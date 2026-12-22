# 视频问答请求路径

```mermaid
flowchart TD
    UI[React console] --> API[FastAPI gateway]
    E[Benchmark client] --> API
    API -->|Upload| V[Original video and ffprobe metadata]
    API -->|Turn| S[Session lock and worker affinity]
    H[Worker health] --> S
    S --> Q[Worker concurrency slots]
    Q --> B[Visual budget and clip selection]
    V --> B
    B --> T[Token count and history trimming]
    B -.-> P[Optional comparison prefill]
    T --> A[Continuous or protected admission]
    A --> W[OpenAI-compatible adapter]
    P -.-> W
    W --> X[Worker 0 with local KV cache]
    W --> Y[Optional worker 1 with local KV cache]
    W --> O[Token deltas and request metrics]
    O -->|SSE| UI
    O -->|SSE| E
    API --> M[Prometheus metrics]
```

## 从视频上传到追问

1. 上传时保留原片并读取元数据。启用视觉预算后，采样器生成适合模型窗口的全局视频。前端利用本地原片跳转时间。
2. 新会话轮询分配 worker。同一会话的问答串行处理，其他会话共享 worker 的并发槽。健康检查发现异常时，允许切换的配置会尝试另一个就绪 worker。
3. 首轮消息保留视频，后续文本追问沿用历史。时间定位从原片提取局部片段。用户可复用最近片段或比较两个窗口。上下文预算同时考虑视频、对话和输出空间。
4. 可选后台任务提前准备比较片段和 KV 前缀。分段预计算允许网关在前台请求到达后放弃后续阶段，已经提交的计算由引擎调度。
5. 网关根据准入策略决定何时提交请求。vLLM 负责真正的批处理和缓存匹配。响应经 SSE 返回，包含会话信息、增量文本和指标。

## 运行边界

- 会话、槽位和预测状态保存在单个网关进程中。多个网关实例需要独立协调。两个 worker 的 KV 与多模态缓存彼此独立，切换可能需要重新预热。
- 并发模式按请求读取 vLLM 原生指标，缺失值保留为空。单槽计数器差分只适用于独占 worker。网关预测值单独记录。
- 默认 mock 模式用于验证 HTTP 和 SSE 协议。真实视频采样和推理需要 real 配置、FFmpeg 及已运行的模型服务。

参阅 [API](api.md)、[准入参数与观测](worker_protocol.md)及[实机回放](cache_replay.md)。
