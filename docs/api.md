# API contract

Gateway 支持进程内 mock 和已启动的真实 vLLM worker。通过 `/readyz` 的 `detail` 查看当前模式和就绪 worker。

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

## Session and worker concurrency

每个 worker 使用 `routing.max_concurrent_requests_per_worker` 配置的 semaphore。超出并发上限的 turn 在 worker 槽位前排队，释放发生在 SSE 正常完成、异常或取消的 finally 路径。

## Session recovery

每轮默认生成上限为 256 tokens，允许显式指定 1 到 4096。前台只发起一次生成请求。即使 worker 返回 `finish_reason=length`，也不会自动续写。

- **成功**　真实 worker 必须返回 `data: [DONE]`，拼接后的回答必须包含非空白文字。`delta.content=null` 不产生文字，非空回答保留原始空格。兼容省略 `finish_reason` 的 worker。网关依次发送 `meta`、`token`、`metrics` 和 `done`。只有 `done` 的 ASGI 发送调用成功返回，才在会话锁内写入一轮历史并更新片段记忆。这个边界无法证明浏览器已收到数据。
- **生成失败**　空回答、纯空白、仅 usage、损坏的 JSON、worker 报错、`abort`、`error` 或缺失 `[DONE]` 都使本轮失败。已开始的 SSE 仍为 HTTP 200，网关以 `error` 事件结束，`code` 为 `worker_error`，不发送 `done`。`message` 和会话中的 `last_error` 不回显上游异常。客户端应丢弃本轮临时输出，可以在原会话重新提问。会话从 `error` 恢复为 `active`，`recovery_count` 增加一次。
- **中断**　网关在完成前检测到客户端断连或发送被取消时，不提交本轮记录，也不要求客户端收到错误事件。取消的 SSE 轮次计入 `cancelled_count`，会话仍为 `active`。仅收到 `metrics` 不能判定成功。
- **历史和资源**　失败与取消均保留此前已成功提交的历史和片段窗口，包括首轮重试所需的视频引用。已分配的轮次编号仍计入 `turn_count`，重试使用新的编号。流结束时释放会话锁、并发槽位、准入状态和片段引用。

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

每轮问答先获得当前会话锁，SSE 结束或异常后释放。不同会话可以并发访问同一 worker。删除会话会等待已开始的问答结束。

- `metrics.worker_response_id` 对应 `chatcmpl-` 加 `metrics.request_id`。明确的 ID 冲突会使该轮失败。
- `metrics.cache.attribution` 为 `vllm_request_usage` 时，命中量直接来自这一轮的 `usage.prompt_tokens_details.cached_tokens`。APC 分母为本轮所有 prompt token。按负载统计时用总命中量除以总输入量。
- 并发下没有可靠命中量时，归因标为 `unavailable`，相关数值为 null。原生计数为 0 表示确实未命中。多模态处理缓存、GPU 和 KV 占用仍为共享指标，不能从重叠窗口推算各请求的占用。
- 默认单槽旧配置保留 `worker_counter_delta_single_concurrency`，要求使用者独占该 worker。其他网关或外部请求会影响差分。若请求前的指标抓取失败，累计读数可能被误记为单次用量。请参阅[缓存观测边界](known_issues.md#缓存观测与并发)。
- `metrics.timing.session_queue_ms` 记录会话等待，`queue_ms` 记录网关槽位等待，`admission_wait_ms` 记录预检后等待提交生成的时间，`engine_queue_ms` 记录 vLLM 从入队到首次调度的等待。`foreground_queue_ms` 为这四项之和，缺少引擎数据时为 null。各项不含视频处理和预检，已经包含在端到端 TTFT 中。
- `admission_reason` 的取值有 `continuous`（未启用）、`short`（短输入）、`clear`（无需等待）、`after_prefill` 或 `after_decode`（遇到的第一个阻塞阶段）、`deadline`（等待到期）。真实模式下直接提交的等待为 0。mock 模式的准入字段为 null。
- `tpot_ms` 等于原生 `decode_ms` 除以输出 token 数减一。生成不足两个 token 或缺少引擎计时时为 null。SSE 文本块可包含多个 token，客户端相邻文本块的间隔应单独统计。
- `prefill_ms` 为首次调度到引擎首 token，包含期间发生的交错执行。`decode_ms` 为首末 token 时间差。两者均为经过时间。TTFT 包含客户端或网关到首个非空文本块的整条路径。

- `prefix_hit_tokens` and `prefix_hit_ratio` describe local KV prefix reuse.
- `mm_cache_queries` and `mm_cache_hits` describe multimodal cache item reuse.
- `video_prefix_end` and `encoder_recompute` remain nullable until vLLM exposes a direct per-request encoder boundary.

## Context budget

真实模式将完整聊天消息发送给当前路由选中的 worker 的 `POST /tokenize`。计数与生成共用消息组装逻辑，使用相同的模型、首轮视频引用、历史和当前问题。计数包含聊天模板和生成提示（`add_generation_prompt=true`）。只有 mock 模式使用字符估算和 `video_token_reserve`。

```yaml
context:
  max_model_len: 8192
  safety_margin_tokens: 128
```

- 有效上限取配置的 worker 上限和 `/tokenize` 返回上限中较小的值。worker 未配置上限时使用 `context.max_model_len`。
- `prompt_budget = max_model_len - max_tokens - safety_margin_tokens`。例如 8192 − 256 − 128 = 7808，输入恰好 7808 时保留全部历史。
- 正常每轮计数一次。超限时先移除最早的一轮普通文本问答并复查。仍超限时按整轮边界二分查找最小裁剪量。最后才允许移除首轮回答和首轮问题文字，保留首轮视频引用和当前问题。
- 此时仍超限则返回 HTTP 413。计数服务失败或响应无效则返回 HTTP 502，可重试。两种错误都在 SSE 开始前返回，失败不会把候选裁剪结果写入会话。只有生成成功才更新模型历史，浏览器仍显示完整聊天记录。
- 计数和生成共用 worker 并发槽位。计数发生在生成指标采样前，可能增加整体等待时间、预热多模态缓存。worker 的生成耗时不含预算检查。

SSE 的 `metrics.context` 提供以下字段。

| 字段 | 含义 |
|---|---|
| `count_source` | 真实模式为 `vllm_tokenize`，mock 为 `estimate` |
| `original_prompt_tokens`、`preflight_prompt_tokens` | 裁剪前和最终发送前的输入计数 |
| `prompt_tokens` | 生成时的 `usage.prompt_tokens`，缺失时采用最终预检值 |
| `estimated_prompt_tokens` | 仅 mock 模式有值 |
| `prompt_budget`、`max_tokens`、`max_model_len` | 输入预算、预留输出和有效上下文上限 |
| `remaining_tokens` | `max(0, max_model_len - prompt_tokens - max_tokens)`，包含安全余量 |
| `history_messages`、`trimmed_messages`、`trimmed_turns` | 此次发送的历史消息数、本轮移除的消息数和普通问答轮数 |
| `protected_video`、`stripped_protected_text` | 是否保留视频、是否移除首轮问题文字 |

## 自动视频采样

91 的两个真实配置启用 `context.visual_token_budget: 6912`，适用于当前 Qwen2.5-VL 模型及其视频占位符 ID 151656。同时关闭全局和局部采样时，两个预算都应设为 0。运行时需要带 libx264 的 FFmpeg 和 ffprobe。

上传保留原文件及原始元数据。服务按时长、分辨率、帧率和宽高比选择帧数与 28 像素网格，按展示时间均匀采样，保持原时长和画面比例。推理副本不含音频，输出到 `data/videos/sampled/`，临时文件通过时长和总帧数校验后才发布。短片在保守估计可容纳时直接使用原片。同一进程一次只运行一个转码任务，单次 FFmpeg 最长执行 180 秒。清理原视频时也应清理对应推理副本。

- 上传响应新增可空的 `sampling`，包含 `width`、`height`、`frames`、`visual_budget`、`estimated_video_tokens` 及 `processing_ms`。浏览器播放原片。
- 生成前使用实际 worker 的 `/tokenize` 校验总量并统计视频占位符。首轮若输出预留较大或问题太长，会下调视觉预算，重新采样一次并复核。已经建立的会话保持同一个视频引用，后续超限时沿用历史裁剪策略。
- `metrics.usage.video_tokens` 是实际视频占位符数量。若采样已启用但 worker 未返回预期的占位符，返回 502。无效媒体或采样失败返回 422，空间仍不足则返回 413。预检失败不会提交历史。
- `metrics.timing.ttft_ms` 从网关处理本轮请求开始，到第一个非空文本块，包括排队与预检。`total_ms` 包含生成和指标采集。`queue_ms` 表示网关等待 worker 槽位的时间。真实模式下缺失的引擎计时留空。上传及全局副本首次生成耗时单独计量。本轮局部提取耗时包含在 TTFT 内。

## 按时间戳提取局部片段

91 的两个真实配置都使用下列预算。worker 比较时必须允许同一请求包含三个视频，并能读取网关的原片及采样目录。

```yaml
context:
  visual_token_budget: 6912
  local_video_token_budget: 2304
  local_video_memory: true
  local_cache_entries: 32
  comparison_prefetch: on_pair
```

例如向现有的 `POST /v1/sessions/{session_id}/turns` 发送以下请求，无需新增客户端字段。

```json
{"question":"02:28 到 02:34，合影里有几个人？","max_tokens":256,"stream":true}
```

- 600 秒 16:9 高清原片默认产生 448 × 252 的 64 帧全局视频，约每 9.38 秒一帧，使用 4,608 个视觉 tokens。全局视频在首次成功生成后固定保留在历史首部。省略局部预算或设为 0 可使用全部 6,912 个 tokens 采样全局 96 帧。
- 单片段支持一个时间点或一个连续区间，可写 `02:28`、`00:02:28`、`2分28秒`、`02:28–02:34` 或 `02:28 到 02:34`。以本次上传文件开头为零点。单点窗口为 4 秒，靠近边界时整体平移，短于 4 秒的原片使用全片。时间越界、倒序或歧义输入返回 HTTP 422。比较时支持「比较 00:00到00:03 和 02:28到02:34」或「比较 02:31 和 09:45」。
- 从原片定位并提取局部片段，按时长和宽高比选择尺寸与帧数，最长取 24 帧。16:9 视频的 4 秒片段通常为 896 × 504、8 帧，6 秒片段通常为 728 × 392、12 帧。长区间仍会稀疏采样。短动作尽量指定窄时间段。
- 计数和生成共用消息构造。历史中保存全局引用、原始问答与时间范围。连续使用同一组片段时，把视频放回仍在上下文内的第一条对应问题后。切换片段时移除旧媒体，保留文本。历史不会保存临时文件路径。
- 全局和局部预算分别校验。按 Qwen2.5-VL 展开后的连续视频占位符段数区分各视频。首轮超限优先缩小全局输入。后续保持前缀并尝试裁剪旧文本。仍然超限则返回 413，可降低 `max_tokens` 或缩短问题后重试。
- `metrics.usage.global_video_tokens` 与 `local_video_tokens` 之和为 `video_tokens`。单片段兼容 `metrics.focus`。双片段和全片时该字段为 null，请统一读取 `metrics.focus_clips`。
- APC 为整个请求的前缀命中比例。全局视频可继续复用，每个新局部片段仍要处理，因而总体命中率可能降低。只有单槽旧配置使用的计数差会受其他请求影响。

## 局部片段缓存和跨轮记忆

`POST /v1/sessions/{session_id}/turns` 的可选请求字段 `focus_mode` 默认为 `auto`。例如连续发送下列问题，每次等待 SSE 完成。

```json
{"question":"02:31 画面有几个人？"}
{"question":"他们穿什么颜色？"}
{"question":"00:01到00:02 有几个人？"}
{"question":"哪组人更多？","focus_mode":"compare"}
{"question":"概括视频内容","focus_mode":"global"}
```

| 模式 | 行为 |
|---|---|
| auto | 按明确的时间定位。未写时间时，比较类措辞触发双片段，普通问题沿用最近片段。明确询问整片时退出隐式追问。没有活动片段则看全片。 |
| last | 未写时间时强制回到最近一个片段。缺少片段时返回 422。 |
| compare | 按提问顺序比较最近两个不同的时间范围，允许显式指定两个范围。缺少第二段时返回 422。 |
| global | 只使用全局视频和文本历史，关闭后续隐式追问，保留两个时间范围用于手动回看。 |

自动选择使用关键词规则。指代不明确时可从页面选择范围。会话只记住最近两个不同范围的提问顺序。初次比较把 2,304 个局部 tokens 平分，每段不超过 1,152。优先使用提前生成的副本，缺失时从已缓存的单段文件缩放，单段文件也缺失时从原片重建。同一对片段可以继续复用。若对应的单段回答仍在上下文中且超过四个字符，会取最多 100 个字符作为该段的核对线索。它可能包含模型误判。请用时间标签核实重要细节。

SSE 的 `metrics.focus_source` 取值为 `timestamp`、`followup`、`previous`、`compare`、`global`。每个 `focus_clips` 元素包括起止毫秒、宽高、帧数、实际 `video_tokens` 和 `processing_ms`。片段准备计时包括查找、探测、等待采样槽位、编码与校验，多个元素的时间可相加。它已计入网关 TTFT。

| cache_status | 片段文件的来源 |
|---|---|
| hit | 命中相同预算的文件，跳过 FFmpeg |
| prefetch | 首次使用已在后台生成的比较副本 |
| wait | 等待在途预生成完毕后复用，等待计入本轮耗时 |
| resize | 从已缓存的单段文件生成对比尺寸，仍需 FFmpeg |
| miss | 从原始视频读取 |
| off | 关闭跨轮记忆的旧版临时采样 |

缓存键包括会话、源文件路径和文件版本、起止毫秒和该段预算。默认每个网关进程最多保存 32 份文件，优先淘汰尚未使用的比较副本，其余按最近使用顺序淘汰。生成成功后才写入记忆和文件缓存，失败或取消会释放未提交文件。在用文件延迟到响应关闭才释放。删除会话或网关正常退出会回收文件。进程异常终止可能遗留 `sampled/clip-*`，不会被新进程当作可用缓存。

`local_cache_entries: 0` 只关闭文件保留。设 `local_video_memory: false` 可恢复每轮仅按显式时间戳临时提取的策略。文件命中、vLLM 多模态缓存和 APC 分别计量。文件可复用时若 KV 已淘汰、前缀变化或请求切到另一 worker，APC 仍可能未命中。

### 比较副本预生成

启用局部记忆后，在 `context.comparison_prefetch` 选择策略。修改配置后重启对应网关。

| 值 | 新提取一个单段时的行为 |
|---|---|
| `disabled` | 缺省行为。等用户提出比较时再缩放。 |
| `always` | 每个新单段都尝试生成一份半预算副本。若用户只追问同一段，副本会占用额外 CPU 时间和磁盘空间。 |
| `on_pair` | 91 真实配置使用此值。会话中已有一个不同的单段缓存时，为该段和新段补齐比较副本。只问一段时不触发。 |

后台任务复用按需缩放的尺寸、帧数、编码链和 ffprobe 校验，与本轮预检和推理重叠。只有本轮成功且源片段仍在缓存中才发布。重复请求可以等待同一任务，失败时走按需路径。网关最多允许两个未完成的预生成任务，并与前台共用一个 FFmpeg 槽位。缓存余量不足时跳过预生成。文件上限只统计留存的缓存，正在生成或仍被请求持有的临时文件可能额外占用磁盘。

`processing_ms` 只包含本轮获取片段的时间，已经完成的后台工作不会再次计入。该策略不向模型发送额外请求，不会提前构建比较问题的 KV。直接一次性指定两个新时间范围时没有先前单段可复用。用户问过两个时间段后也可能不比较，仍有产生闲置副本的可能。

### 比较片段 KV 前缀预计算

在真实网关的 `context` 配置中选择 `comparison_prefix`，保存后由新启动的网关生效。无需改变客户端接口或重新加载模型。

| 值 | 双片段请求的顺序 | 后台推理 |
|---|---|---|
| `disabled`（默认） | 问题、两段视频及其标注、作答提示 | 无 |
| `reorder` | 两段视频及其标注、作答提示、问题 | 无 |
| `precompute` | 与 `reorder` 相同 | 条件满足时预先计算共同前缀 |
| `cost_aware` | 与 `reorder` 相同 | 按该 worker 的历史收益、竞争和 KV 余量决定是否预计算 |
| `preemptible` | 与 `reorder` 相同 | 第一段完成后释放槽位，有前台请求时放弃第二段 |

例如，在现有真实 worker 的配置中保留全局和局部预算，并使用下列字段。

```yaml
context:
  max_model_len: 8192
  safety_margin_tokens: 128
  visual_token_budget: 6912
  local_video_token_budget: 2304
  local_video_memory: true
  local_cache_entries: 32
  comparison_prefetch: on_pair
  comparison_prefix: precompute
```

预计算要求开启 APC、局部记忆和文件预生成，且文件缓存至少有四个位置。多槽模式只允许 preemptible 预计算。precompute 和 cost_aware 仍要求单槽。
一次只问单个时间段、一次性指定两个新时间段、直接重复命中单段文件均不会触发新的 KV 预计算。

1. 新提取的单段问答成功结束、会话记住两个不同时间段后，网关延迟 100 ms 尝试预计算。每个 worker 最多有一个此类任务，不累积队列。
2. 任务核对会话轮次、worker 归属、健康、并发槽及 worker 的运行和排队指标。仅读取已就绪的两份比较副本，持有文件引用直至任务退出。
3. 按完整历史、相同的双片段顺序及固定作答提示构造请求，问题位置填入占位符 `。`。调用 `/tokenize` 检查窗口和视觉预算，再次确认 worker 空闲后提交非流式请求，限制为一个输出 Token。结果不写入问答历史，不增加轮数，不进入 SSE。
4. 真实比较始终重新执行精确预算检查。APC 只复用相同的完整前缀块。历史裁剪、视频变化、worker 切换或缓存淘汰都可能减少命中。立即追问会使尚未提交的旧任务失效，已进入计算的任务可能让新请求等待剩余时间。
5. 任务超时为 5 秒。失败时正常问答仍可继续。删除会话或关闭网关会取消后台任务并释放文件引用。worker 管理 KV 的淘汰，删除会话不会清空整个共享 KV 池。

通过 `/metrics` 查看 `videoqa_comparison_kv_total{worker_id,outcome}` 和
`videoqa_comparison_kv_seconds`。计时从短暂延迟后开始，包含空闲检查、预检和预计算。
`completed` 代表预计算已返回且长度匹配。是否真正复用应再看前台的 APC 命中量和新算 Token 数。
一次空闲检查只能观察当前负载，无法预知随后到达的请求。多人共用 worker 时应同时监测排队和无效预计算成本。
重排会改变模型的视觉与问题顺序，可能改变回答。需要恢复原顺序时使用 `disabled`。

### 成本感知的比较片段预计算

将以上示例中的 `comparison_prefix` 改为 `cost_aware`。默认仍为 `disabled`。要单独测量预计算收益，请用消息顺序相同的 `reorder` 作基线。各模式均可继续预生成比较文件。

每个网关进程为每个 worker 独立维护最近 32 个已观察到结果的候选。即使跳过预计算，用户的下一轮行为也会反馈给策略。仅当下一轮成功且两段时间窗及顺序相同才算比较。成功的其他请求和 60 秒内明确删除会话记为未比较。失败、切换 worker、超时无反馈及关闭网关均不参与学习。待反馈表最多保留 128 条，网关重启后重新学习。

调度器采用秒为单位的启发式评分。首次估算后台耗时 D 为 0.90 秒，以后按 20% 权重纳入每次完成耗时。上一阶段在单槽 3090 上约 0.9 秒工作节省 0.75 秒，因此使用 5D/6 作为最长收益估计。迁移到其他硬件时需重新验证。

- 比较概率 p 为（比较次数 + 1）除以（反馈数 + 2）。间隔从上一轮完成到下一轮进入网关，排队前计时。
- W 为在历史比较间隔下，预计用户到达时仍需等待的平均秒数。按 100 ms 延迟加 D 再减去间隔，截断到 0 到 D。没有记录时取零。
- B 为其他请求在过去候选窗口内到达时，按预计剩余工时累计的平均阻塞。取最近两个样本和全窗口平均值中较高的一项。即使候选被跳过也记录到达。它只覆盖本进程看到的竞争。
- K 为（两个局部预算之和 + 128 个模板预留 token）除以当前未占用的 KV 容量，最多为 1。活动用量不反映闲置可回收前缀的驻留情况。
- 评分为 `p × (5D/6 − W) − (1−p) × D − 0.25 × p × W − B − D × K`。额外的 0.25 是保护前台排队体验的权重。仅在评分为正、未占用容量至少能容纳一个模型窗口且两次空闲检查通过时提交。此分值用于决策，不能当作实测延迟。

`videoqa_comparison_score_seconds` 给出最近一次评分。`videoqa_comparison_feedback_total` 以 `compared`、`other`、`ended` 记录用户行为。`videoqa_comparison_kv_total` 还可见 `low_value`、`contention`、`capacity` 和 `unavailable`。worker 指标不完整、正在处理其他请求或无法确认单引擎容量时，跳过本次预计算。反馈计数只能判断比较意图。实际新增 KV 命中量仍需核对相同前缀的请求。策略可能错过冷启动的首次比较，也可能在流量突变后短暂误判。

### 前台优先的分段预计算

选择 `context.comparison_prefix: preemptible` 即可启用，依赖与 `precompute` 相同。该模式沿用空闲准入，独立于 `cost_aware` 的历史评分，适合用来验证前台在后台计算期间抵达时的等待与复用。默认配置仍为 `disabled`。

1. 记录本地 worker 的前台到达计数。每个前台请求在等待信号量前递增计数，同会话与其他会话都生效。
2. 第一段按双片段格式渲染，保留完整历史和带标注的第一个视频，结束当前用户消息。真实比较使用相同的前缀。两个阶段分别调用 `/tokenize`，校验各自的视觉预算、总长度、会话和 worker 状态。仅第一段能通过预算时，可能发生没有后续复用的额外计算。
3. 每段只在所有槽位空闲且没有前台等待者时提交一次非流式单输出 token 请求，收到完整结果后释放槽位。第一段结束时把调度权交还事件循环。若前台到达计数变化、会话失效或本地槽位不再空闲，就放弃后续提交。第二段预检期间也复查这些条件。没有竞争时第二段提交完整比较占位请求，由 APC 匹配第一段留下的完整块。
4. 单槽下前台可能等待当前阶段完成。多槽下前台可直接获得剩余槽位，随后由 vLLM 决定首次调度时间。该机制只控制本进程提交的请求，无法打断已经运行的 GPU 算子，也无法保证其他网关的请求优先。它不续跑放弃的后台任务。正常问答通过原有上下文管理和 APC 自行复用 KV。两次预检和两次短生成会增加空闲时的开销。

用 `videoqa_comparison_stage_seconds_count{worker_id,stage}` 查看各阶段的提交次数，`stage` 为 `first`、`pair` 或原策略的 `full`。直方图覆盖持槽生成耗时，包括异常退出。用 `videoqa_comparison_kv_total{outcome="yielded"}` 统计第一段完成后因本地到达、状态或槽位变化放弃第二段的次数。`stale` 表示开始前已失效，`busy` 可表示远端忙，`completed` 表示计划的阶段均完成。只有对照真实前台命中量及新增完整块才能判断复用收益。

## 缓存预测指标

在 `routing.prefill_admission: cache_aware` 下，SSE 的 `metrics` 事件包含以下 `metrics.cache` 字段。其他策略下这些字段为空。预测在生成提交前记录，实际值在流末按请求 ID 从 vLLM 读取。

| 字段 | 含义 |
|---|---|
| predicted_cached_tokens | 按同 worker、同会话的最近成功前缀估计的可复用 token 数 |
| predicted_prefill_tokens | 预检输入长度减去预计命中量 |
| prediction_source | prefix 表示有公共块。cold、changed、unavailable、expired、pressure 分别表示无记录、前缀变化、摘要不可用、过期及超出预留预算 |
| actual_prefill_tokens | 原生 prompt_tokens 减 prefix_hit_tokens，缺失时为 null |
| prediction_error_tokens | 预计剩余量减实际剩余量。负值代表低估工作量 |
| fast_path | 是否因缓存预测而在其他请求已开始输出时提前放行 |

`metrics.timing.admission_reason` 额外支持 `cached_decode`。它表示提交时的网关状态。确认是否真的进入同一批次需检查引擎时间戳。可用 Prometheus 直方图 `videoqa_prefill_absolute_error_tokens` 按 worker_id、source 和 fast 查看误差，不带用户或会话标签。
