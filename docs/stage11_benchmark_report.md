# 第十一阶段双 worker 压测与回归报告

## 1. 验收目标

本阶段验证双真实 worker 服务在以下条件下可运行：

- 两个 TP=1 的 Qwen2.5-VL-7B-Instruct 分别占用 GPU0 和 GPU1。
- session 创建按轮询分配，后续 turn 保持 worker affinity。
- 任意一个 worker 不健康时，网关仍可服务，并将绑定 session 切换到另一个 ready worker。
- SSE、Prometheus queue 指标和 APC 观测继续可用。
- 回归测试不依赖 pytest 才能执行。

## 2. 实验环境

| 项目 | 配置 |
|---|---|
| GPU | 2 x NVIDIA GeForce RTX 3090 |
| 模型 | Qwen2.5-VL-7B-Instruct |
| vLLM | 0.31.0 |
| worker-0 | GPU0, `127.0.0.1:8101` |
| worker-1 | GPU1, `127.0.0.1:8102` |
| 网关 | `127.0.0.1:8000` |
| max_model_len | 8192 |
| max_num_seqs | 1 / worker |
| gpu_memory_utilization | 0.82 |
| prefix caching | enabled |

## 3. 压测方法

使用 `scripts/stage10_concurrency_probe.py` 创建四个独立 session，并同时发送一个短问题。四个 session 轮询分配为 `worker-0, worker-1, worker-0, worker-1`。每个请求使用 `max_tokens=8`，通过 SSE 读取 `meta`、token 和 metrics 事件。

压测命令：

```bash
python scripts/stage10_concurrency_probe.py \
  --base-url http://127.0.0.1:8000 \
  --video-id <video_id> \
  --requests 4 \
  --max-tokens 8
```

## 4. 结果

| 指标 | 结果 |
|---|---:|
| HTTP 成功率 | 4/4 |
| 网关总 wall time | 579.9 ms |
| worker-0 请求耗时 | 202.6 ms / 392.7 ms |
| worker-1 请求耗时 | 393.2 ms / 579.3 ms |
| SSE token 数 | 8 / request |
| meta worker 与 session 分配一致 | 4/4 |
| readiness | 200，两个 worker ready |
| worker-0 queue wait 累计 | 0.1907 s |
| worker-1 queue wait 累计 | 0.3815 s |

两个 worker 的第二个请求排队，符合每 worker 一个并发槽位的配置。queue wait 是网关进程累计值，包含压测前已经完成的请求，不能直接视为本次四请求的精确分解。

## 5. 故障切换结果

测试步骤：

1. 创建绑定 worker-1 的 session。
2. 停止 worker-1。
3. 查询 `/readyz`。
4. 对原 session 发送下一轮问题。

结果：

```text
worker-1 /health -> connection failed
/readyz -> 200, ready_workers=worker-0
turn -> 200 SSE
meta.worker_id -> worker-0
session.recovery_count -> 1
```

worker-1 恢复后，`/readyz` 再次列出两个 ready worker。由于两个进程不共享 KV cache 和 multimodal encoder cache，切换后的命中率变化是预期行为。

## 6. APC 观测解释

当前 adapter 对选中的 worker 读取请求前后的 vLLM Prometheus counter，并使用差值计算：

- `prefix_cache_queries`
- `prefix_hit_tokens`
- `prefix_hit_ratio`
- `mm_cache_queries`
- `mm_cache_hits`
- `mm_cache_hit_ratio`

指标带有：

```text
attribution=worker_counter_delta_single_concurrency
```

该归因依赖 `max_num_seqs=1`。提高单 worker 并发后，多个请求可能同时更新全局 counter，需要改用请求级 tracing 或 vLLM 原生请求指标才能保证严格归因。

## 7. 自动化回归

回归入口：

```bash
PYTHON=/home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python \
  ./scripts/run_regression.sh
```

当前套件包含三个不加载真实模型的测试：

- 两个 real adapter 的 affinity 和 APC counter delta。
- 一个 worker 不健康时的 spillover 与 `recovery_count`。
- 单 worker 故障时 `/readyz` 保持可服务状态。

实测结果：

```text
Ran 3 tests in 0.048s
OK
```

服务器环境未安装 pytest，因此脚本使用标准库 `unittest` 作为必选回归路径。若检测到 pytest，则额外运行既有 pytest 测试树。
