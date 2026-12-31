# vLLM worker 协议与前台准入

## 并发边界

Gateway 只连接已经启动的 HTTP worker。real 模式支持一个或多个 worker。每轮先锁定会话，再检查健康状态和亲和路由，然后等待 worker 槽位。会话锁覆盖预检、生成和 SSE 清理，保证下一轮只读取已经提交的历史。不同会话可以同时在同一 worker 上执行。锁和槽位属于单个网关进程。

| 配置 | 含义 |
|---|---|
| routing.max_concurrent_requests_per_worker | 本进程允许同时准备或执行的请求数 |
| workers[].max_num_seqs | vLLM 的调度序列上限 |
| workers[].enable_chunked_prefill | 省略时沿用引擎默认值 |
| workers[].max_num_batched_tokens | 引擎每步 token 预算，关闭分块时要覆盖模型窗口 |
| workers[].per_request_metrics | 同时启用 --enable-prompt-tokens-details 和 --enable-per-request-metrics |

[91 配置示例](../configs/server91-batching.yaml) 使用 vLLM 0.31.0、单进程网关和一张空闲的 RTX 3090。该版本对 Qwen2.5-VL 明确警告关闭 Chunked Prefill 可能造成错误结果或进程崩溃，关闭组只作实验对照。启用分块时，预算足够容纳整个输入的请求仍可能一次完成。槽位上限也不代表每步实际批量。

## 前台流的成功条件

网关按 vLLM 的 OpenAI 兼容格式逐行处理 `data:`。回答应包含非空白文本，并以 `data: [DONE]` 结束。单独的用量块可位于最后一段文字和结束标记之间。`finish_reason` 可省略，`length` 不触发自动续写。上游错误、`abort`、损坏的 JSON 及提前结束会中止该轮。下游客户端需读到网关的 `done` 事件，HTTP 200 或单个 `metrics` 事件都不足以判定成功。详见[会话恢复](api.md#session-recovery)。

## 前台与后台请求

使用 preemptible 时，每个 worker 最多有一个后台比较任务。每段提交前检查本地等待者、活动请求、会话状态、前台到达计数和引擎负载。后台占用一个槽位，前台可占用其余槽位。前台到达后放弃还未提交的后续阶段。已提交的部分由 vLLM 原生调度，网关无法中断 GPU 算子。多进程部署要另行协调后台准入。

## 解码感知准入

每个真实 worker 在一个网关进程内维护独立状态。前台先并行准备媒体并完成 `/tokenize`，在即将提交生成请求时才检查以下 `routing` 参数。

| 参数 | 省略时 | 影响 |
|---|---|---|
| `prefill_admission` | `continuous` | 设为 `decode_aware` 启用准入等待，`cache_aware` 另见下文 |
| `long_prefill_tokens` | 2048 | 以展开后的完整 prompt 为准，达到阈值的请求需要检查保护状态 |
| `max_prefill_wait_ms` | 1600 | 每个请求独立限时，到期允许提交，事件循环繁忙时实际等待可能稍长 |
| `protect_initial_prefill` | false | 为 true 时，已提交的长首问从提交时就获得保护 |

有历史的追问提交后立即获得保护。任意请求收到首个非空文本后都进入解码保护，直到流结束、失败或取消。每次放行唤醒的等待者前都会重新检查状态。短输入直接通过。等待期间仍然占用网关槽位。后台预计算沿用原有独立的空闲检查和分段放弃机制。

关闭首问保护时，多条长首问可在收到首字前一起进入引擎，它们之间仍可能互相阻塞。开启该项且将等待上限提高到 4500 ms 可以测试更保守的策略。长输入密集时，生成提交可能退化到近似串行。短请求、到期放行、别的网关及已提交的工作都可能打断保护。网关不调整引擎每步预算，也无法抢占已经执行的算子。

输入长度只用于判断潜在开销。APC 命中量在完成后才可知，不参与当前决策。监控可按 `worker_id` 和 `reason` 查看 `videoqa_prefill_admission_seconds` 直方图。它只记录已获准提交的前台请求，等待中断开的请求由 SSE 取消指标记录。

## 请求与响应

1. 首轮将全局视频引用写入 user 消息。成功后将该消息和回答保存到会话历史。追问时通过历史重发视频引用，按需附加局部片段。每轮独立调用 /tokenize 和 /v1/chat/completions。
2. 前台采用 OpenAI SSE 和 stream_options.include_usage。后台使用非流式单 token 请求，两者使用独立的 X-Request-Id。网关对客户端发送 meta、token、metrics、done，失败时可发送 error。
3. 核对响应 ID 后，从 usage 和 metrics 读取实际命中量、排队时间、首次调度到首 token 的时间与生成时间。请求级归因不对共享计数器做差分。并发时缺失的字段保持 null。详见 [API](api.md#apc-and-multimodal-cache-fields)。
4. /readyz 和每轮问答都会触发健康检查。Gateway 不会自动重启 worker 或应用新的引擎参数。切换 worker 后要重新建立局部 KV 缓存。

排查时可用独占的测试 worker 记录完整窗口前后的 Prometheus 计数，汇总前台和后台的实际响应进行对账。窗口必须无其他流量，前后台全部完成。对账只能验证总量，单条归属还需核对每个请求和响应的 ID。

## 按缓存预测放行追问

`routing.prefill_admission: cache_aware` 仅影响网关对真实 worker 的提交时机。请求仍携带原始消息和所有视频引用。服务端不会根据预测删除输入或替换 KV。

1. 复用上下文预算最终选中的 `/tokenize` 结果。对 Qwen2.5-VL 按 16 tokens 分块做累计摘要。到达每段视频的第一个占位符时加入其位置、路径、文件设备、inode、长度和时间戳。依赖项目在租约内保持文件不变的约定。媒体顺序、模板、历史文本、裁剪和模型变化会限制公共前缀。
2. 每个 worker 独立保存至多 128 个会话，每个会话只看最近一次成功的前台或后台请求。只计完整块，至少留一个输入 token，不预测上一轮生成文本。没有可用记录时按全量输入估算。MM 处理缓存和本地片段缓存不作 KV 凭证。
3. 以 `cache_ttl_seconds`（30 秒）和 `cache_capacity_tokens`（28,672 tokens）限制复用范围。每次提交预留待计算输入和输出上限，按块向上取整。最近一次提交完成且没有更新的提交时，按实际输入、命中和生成量结算。并发中较早的请求保留原预留量，失败和取消不产生可复用记录。健康检查失败、实际命中低于预测、长度不一致或缺少原生 APC 明细时清空当前 worker 的记录。删除和迁移清理对应会话。
4. 该模式自动保护首问。完整输入不超过 `fast_prefill_tokens`（256）的短请求直接通过。对更长的输入，若有回答已开始输出、当前无人处于首字前阶段且命中预测非零，预计剩余不超过阈值则放行一条。首个非空文本、结束和取消会唤醒等待者重新预测。其余请求等到保护解除或 `max_prefill_wait_ms` 到期，示例为 4,500 ms。到期放行仍有打断 Decode 的风险。此模式的短输入界限使用 `fast_prefill_tokens`，必须小于 `long_prefill_tokens`。
5. 网关无法直接检查 vLLM 的块表。进程外流量、未观察到的重启、手动清空缓存或逐出都可能令本次预测失准。时间和容量参数应按机器配置调整。多网关共享 worker 时应关闭本策略或增加统一的驻留信号。观测字段见[接口文档](api.md#缓存预测指标)。
