# 视频问答的请求路径

拿[演示中的两个镜头](demo.md#对照-a-和-b)为例。上传时只传一次原片。之后每次提问，网关根据问题准备模型需要的画面，再把回答和时间信息送回浏览器。

| 用户操作 | 网关处理 | 相关文档 |
| --- | --- | --- |
| 定位 00:10 的画面 | 保留全片采样，从原片取 00:08–00:12，成功后记为片段 A | [时间标签与原片](demo.md#选两个时刻) |
| 接着问 00:28，再比较 | 更新最近两个时间范围。启用 `on_pair` 后，可提前生成适合比较的片段。未命中时再按需生成 | [片段来源与跨轮记忆](api.md#局部片段缓存和跨轮记忆) |
| 第二个回答只收到一半 | 网关识别上游截断，释放槽位，保留上一次成功的片段。重试第二问时仍然记得 A | [重试演示](demo.md#中断后在原会话重试) |
| 不同会话同时提问 | 同一会话按轮次执行，不同会话可分给不同的模型副本。副本不健康时可在轮次之间切换 | [混合负载回放](gpu-validation.md#片段比较与视频首问争用同一张卡) |

## 双副本部署

[![双副本部署下的请求与返回路径](media/framewise/architecture.svg)](media/framewise/architecture.svg)

同一轮的生成和流式返回由一个副本完成。网关先转发文字，待 ASGI 发送 `done` 返回后再更新历史和最近片段。客户端收到数据的时刻可能更晚。[中断与恢复](demo.md#中断后在原会话重试) · [单卡和双副本实测](gpu-validation.md)

## 组件与可选路径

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
