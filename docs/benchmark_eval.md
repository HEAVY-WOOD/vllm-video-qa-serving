# LongVideoBench 与 Video-MME 统一评测

`benchmarks/run_unified_eval.py` 复用当前 Gateway 的上传、session 和 SSE 接口，在同一条样本记录中保存答案质量和 serving 指标。

## 评测边界

- LongVideoBench 使用带标签的 `lvb_val.json`，Video-MME 使用带标签的验证或测试注释文件。脚本不会自动下载数据集。
- 两个数据集的原始视频和标注文件放在服务器外部目录，避免把受限数据提交到 GitHub。
- `independent` 模式每个问题创建独立 session，准确率最接近公开 benchmark 的单轮协议。
- `per-video` 模式把同一视频的问题放进同一 session，专门观察多轮 APC 和 multimodal cache。它的准确率受历史问答影响，不能直接当作公开 leaderboard 分数。每条结果还带有 `turn_id` 和 `turn_index`，可按首轮与后续轮次切分。
- 默认 `subtitle-mode=none`。LongVideoBench 的官方输入包含视频与字幕交错信息，Video-MME 也分别提供有字幕和无字幕设置。`subtitle-mode=all` 会把本地字幕拼接进文本 prompt，属于服务适配协议，不能与官方帧级协议直接等价。

## 输出指标

每条 `results.jsonl` 记录包括

- `correct`、`gold_answer`、`prediction`、`answer_text`
- `ttft_ms`，从客户端发送请求到第一个非空 SSE token
- `total_ms` 和 `meta_wait_ms`
- `prefix_cache_queries`、`prefix_hit_tokens`、`prefix_hit_ratio`
- `mm_cache_queries`、`mm_cache_hits`、`mm_cache_hit_ratio`
- `queue_wait_ms`，由 Gateway histogram 前后差分得到
- `gpu_start_used_mb`、`gpu_end_used_mb`、`gpu_peak_used_mb`、`gpu_peak_utilization_pct`
- `worker_id`、`gpu_index`、`queue_attribution`、样本元数据

`summary.json` 提供总体和分组统计，`report.md` 提供可直接放进项目文档的表格。

## 数据准备

LongVideoBench 官方目录至少需要

```text
$LVB_ROOT/
  lvb_val.json
  videos/*.mp4
  subtitles/*.json
```

Video-MME 的 annotation 文件可以是官方 JSON 结构。每个视频项包含 `questions`，每个问题包含 `question`、`options`、`answer`。视频可以位于 `$VMME_ROOT/videos`，也可以通过 `--video-mme-video-dir` 指定。

## 命令示例

先启动现有双 worker Gateway，然后在 91 服务器项目根目录执行

```bash
PYTHON=python3

$PYTHON benchmarks/run_unified_eval.py \
  --dataset all \
  --longvideobench-root /data/benchmarks/LongVideoBench \
  --longvideobench-annotations lvb_val.json \
  --video-mme-root /data/benchmarks/Video-MME \
  --video-mme-annotations test.json \
  --base-url http://127.0.0.1:8000 \
  --server-config configs/server91-real-dual.yaml \
  --session-mode independent \
  --subtitle-mode none \
  --limit 50 \
  --concurrency 1 \
  --output-dir data/benchmarks/runs/independent-$(date +%Y%m%d-%H%M%S)
```

随后用同一批样本测多轮 cache

```bash
$PYTHON benchmarks/run_unified_eval.py \
  --dataset all \
  --longvideobench-root /data/benchmarks/LongVideoBench \
  --video-mme-root /data/benchmarks/Video-MME \
  --base-url http://127.0.0.1:8000 \
  --server-config configs/server91-real-dual.yaml \
  --session-mode per-video \
  --subtitle-mode none \
  --limit 50 \
  --concurrency 1 \
  --output-dir data/benchmarks/runs/per-video-$(date +%Y%m%d-%H%M%S)
```

需要观察排队时，把并发调高，例如 `--concurrency 4`。此时 `queue_attribution=ambiguous_counter_delta` 的样本不能当作精确单请求 queue wait，报告仍会保留可归因样本和总体 histogram 计数。

## 报告解读

- APC 使用 token 加权比值 `sum(prefix_hit_tokens) / sum(prefix_cache_queries)`，避免简单平均扭曲长短样本差异。
- multimodal cache 使用 item 加权比值 `sum(mm_cache_hits) / sum(mm_cache_queries)`。
- 显存是请求时间窗口内的采样峰值。采样间隔由 `--memory-sample-ms` 控制，默认 200 ms。极短请求可能只得到窗口边界附近的采样。
- Gateway 当前的 APC 归因依赖 vLLM counter delta，单 worker `max_num_seqs=1` 时最可靠。并发提升后请优先阅读 `queue_attribution` 和 `cache_attribution` 字段。
- APC 和 multimodal cache 是 worker 进程级缓存。正式对比前要固定冷启动或预热状态，不能把上一轮运行留下的缓存当成当前配置的首轮基线。
