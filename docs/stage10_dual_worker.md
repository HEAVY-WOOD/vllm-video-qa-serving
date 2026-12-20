# 第十阶段：双真实 worker 路由与故障切换

## 目标

在两张 RTX 3090 上运行两个 TP=1 的 Qwen2.5-VL-7B-Instruct vLLM worker，网关保持会话亲和性，在单 worker 故障时将会话有界地切换到另一个健康 worker，并保留第九阶段的 SSE 与 APC 计数差分观测。

## 运行配置

配置文件为 `configs/server91-real-dual.yaml`。

| worker | GPU | endpoint | 关键限制 |
|---|---:|---|---|
| worker-0 | 0 | `127.0.0.1:8101` | `max_num_seqs=1`, `max_model_len=8192`, `gpu_memory_utilization=0.82`, eager |
| worker-1 | 1 | `127.0.0.1:8102` | 同上 |

两个 worker 都使用同一个本地 Qwen2.5-VL-7B-Instruct 快照，并开启 `--enable-prefix-caching`。网关使用 `max_concurrent_requests_per_worker: 1`，因此每个 worker 内最多一个请求占用 vLLM adapter 槽位。

## 实现变更

- real mode 根据 `workers` 列表构造多个 `RealVLLMWorker`，移除了阶段六的单 worker 限制。
- `SessionRegistry.create` 轮询分配 worker，后续 turn 继续使用原绑定 worker。
- turn 开始前轮询健康状态。原绑定 worker 不健康时，在 `spillover_on_unhealthy_worker=true` 下调用 `SessionRegistry.reassign`，并记录 `recovery_count`。
- `/readyz` 在至少一个 worker 健康时返回 200，详情列出 `ready_workers`。这样单 worker 故障不会把仍可服务的网关标记为不可用。
- APC 仍由每个 worker `/metrics` 的请求前后 counter delta 计算，当前归因标签保持 `worker_counter_delta_single_concurrency`。

## 验证结果

### 双 worker readiness

```text
GET /readyz
200 {"status":"ok","component":"gateway",
     "detail":"worker_mode=real; ready_workers=worker-0,worker-1"}
```

### Session affinity

连续创建四个 session 得到：

```text
session-1 -> worker-0
session-2 -> worker-1
session-3 -> worker-0
session-4 -> worker-1
```

对前两个 session 连续发送两轮问题，SSE `meta.worker_id` 在同一 session 内保持不变。第二轮两个 worker 均观察到视频前缀命中，示例 `prefix_hit_ratio=0.9339`，`mm_cache_hit_ratio=1.0`。

### 故障切换

停止 worker-1 后：

```text
worker-1 /health -> connection failed
GET /readyz -> 200, ready_workers=worker-0
```

原来绑定 worker-1 的 session 下一轮请求仍成功，SSE meta 变为 `worker-0`，session 状态为：

```json
{"worker_id":"worker-0","turn_count":3,"status":"active","recovery_count":1}
```

切换后的请求在 worker-0 上重新建立前缀，因此 APC 数值应按冷/暖缓存状态解释。worker-1 重新启动后 `/readyz` 恢复为两个 ready workers。

### 4 session 并发压测

同时对四个新 session 发送短问题，结果为：

| 指标 | 结果 |
|---|---:|
| HTTP 成功率 | 4/4 |
| 网关 wall time | 579.9 ms |
| worker-0 首轮/排队请求耗时 | 202.6 / 392.7 ms |
| worker-1 首轮/排队请求耗时 | 393.2 / 579.3 ms |
| 每请求 SSE token 数 | 8 |
| worker-0 queue wait 累计（Prometheus 当前进程） | 0.1907 s |
| worker-1 queue wait 累计（Prometheus 当前进程） | 0.3815 s |

压测中的四个 SSE `meta.worker_id` 均与创建 session 时的分配一致。两个 worker 的第二个请求出现排队，符合 `max_concurrent_requests_per_worker=1` 的预期。

## APC 观测边界

当前每个 worker 仅允许一个并发请求，网关在请求前后读取该 worker 的全局 Prometheus counter，再用 delta 近似归因到当前请求。提高单 worker 并发后，多个请求可能交错更新同一 counter，单请求 APC 归因将不再严格成立。这个限制已保留在 metrics 的 `attribution` 字段中。故障切换后跨 worker 的 KV/encoder cache 不共享，因此命中率下降或重新预热是正常现象。

## 复现

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
VIDEOQA_CONFIG=$PWD/configs/server91-real-dual.yaml \
  ./scripts/run_gateway.sh

# 另开终端运行四 session 并发探针
python scripts/stage10_concurrency_probe.py \
  --base-url http://127.0.0.1:8000 \
  --video-id <已上传视频ID> \
  --requests 4
```

worker 启停仍由外部进程管理。本阶段没有引入 Redis、Kafka、Ray 或第三个 worker。
