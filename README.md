# vLLM Video QA Serving

[![CI](https://github.com/HEAVY-WOOD/vllm-video-qa-serving/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HEAVY-WOOD/vllm-video-qa-serving/actions/workflows/ci.yml)

上传一段长视频，先了解全片，再按时间追问细节、比较两段画面。React 控制台显示逐字回答、片段时间、首字延迟和缓存命中。FastAPI 网关可以连接单个或多个 vLLM worker。

[接口文档](docs/api.md) · [架构](docs/architecture.md) · [调度策略](docs/worker_protocol.md) · [实机回放](docs/cache_replay.md) · [公开数据集评测](docs/benchmark_eval.md) · [更新记录](CHANGELOG.md)

```mermaid
flowchart LR
    C[Console or API client] --> G[FastAPI gateway]
    G --> V[Video sampling and clip memory]
    V --> S[Session affinity and context budget]
    S --> A[Prefill admission]
    A --> W0[vLLM GPU 0]
    A --> W1[Optional vLLM GPU 1]
    W0 --> O[Streaming tokens and cache metrics]
    W1 --> O
    O -->|SSE| C
```

## 无 GPU 快速体验

仅体验界面时，在 `frontend` 下运行 `npm ci && npm run dev`。默认使用浏览器内模拟回答。要验证完整上传、会话和 SSE 链路，使用下面的命令。需要 Python 3.10–3.12、Node.js 22.13+ 和含 ffprobe、libx264 的 FFmpeg。

```bash
git clone https://github.com/HEAVY-WOOD/vllm-video-qa-serving.git
cd vllm-video-qa-serving
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
(cd frontend && npm ci && npm test && VITE_USE_MOCK=false npm run build)
VIDEOQA_FRONTEND_DIST="$PWD/frontend/dist" ./scripts/run_gateway.sh
```

打开 http://127.0.0.1:8000/ 。上面的前端访问实际 Gateway，Gateway 默认使用 mock worker，能验证协议，回答内容由模拟器生成。另开终端在仓库根目录运行 `PYTHON=.venv/bin/python ./scripts/run_regression.sh` 检查后端。

## 接入真实 vLLM

实测环境使用 vLLM 0.31.0 和 Qwen2.5-VL-7B-Instruct BF16。单 worker 需要一张能容纳模型和 KV 的 GPU，双 worker 示例使用两张 RTX 3090。先停止占用同一端口的本项目 mock 网关。以下命令假设已激活上述环境，且模型权重在本地。

```bash
python -m pip install 'vllm==0.31.0'
mkdir -p models data/videos
ln -s /absolute/path/to/your/model models/Qwen2.5-VL-7B-Instruct
export VIDEOQA_CONFIG="$PWD/configs/server91-real-dual.yaml"
./scripts/preflight_91.sh "$VIDEOQA_CONFIG"
python scripts/print_worker_plan.py "$VIDEOQA_CONFIG"
```

将示例中的模型路径换成权重目录。已有 vLLM 环境可以直接在 YAML 中指定 `runtime.python_env`。以 `../` 或 `./` 开头的路径按配置文件目录解析。单卡使用 [single](configs/server91-real-single.yaml)，双卡使用 [dual](configs/server91-real-dual.yaml)。

启动计划只打印命令。为每个 worker 单独打开终端，设置计划中的 `CUDA_VISIBLE_DEVICES` 并执行对应的 `command`。确认 worker 健康后，在设置了 `VIDEOQA_CONFIG` 的终端启动网关。

```bash
curl -fsS http://127.0.0.1:8101/health
curl -fsS http://127.0.0.1:8102/health  # 双卡时执行
VIDEOQA_FRONTEND_DIST="$PWD/frontend/dist" ./scripts/run_gateway.sh
```

检查 `curl -fsS http://127.0.0.1:8000/readyz` 的 `ready_workers` 列表。只要一个 worker 就绪，网关即可返回 200。使用 Ctrl+C 分别停止前台进程。默认监听本机，服务没有内置身份认证。

## 如何选择调度策略

默认使用连续批处理。解码期间的长视频首问可能引起停顿，缓存感知准入可暂缓长输入，同时放行预计只需少量补算的追问。在一组单卡冷首问突增回放中，最长 token 间隔由 1,685.8 ms 降至 33.6 ms，输出吞吐保留基线的 92.83%。四个场景中一个通过全部验收条件，建议先根据自己的流量做对照。[查看四组结果与限制](docs/cache_replay.md)。

## 端到端请求

从项目根目录上传视频。可先用 FFmpeg 生成两秒的示例文件。

```bash
ffmpeg -v error -n -f lavfi -i color=red:s=320x240:d=2 -c:v libx264 data/videos/stage7_smoke_red.mp4
VIDEO_ID=$(curl -sS -X POST http://127.0.0.1:8000/v1/videos \
  -F file=@data/videos/stage7_smoke_red.mp4 | \
  python3 -c 'import json,sys; print(json.load(sys.stdin)["video_id"])')
echo "$VIDEO_ID"
```

创建 session：

```bash
SESSION=$(curl -sS -X POST http://127.0.0.1:8000/v1/sessions \
  -H 'content-type: application/json' \
  -d "{\"video_id\":\"$VIDEO_ID\",\"model\":\"qwen2.5-vl-7b-instruct\"}")
echo "$SESSION"
SESSION_ID=$(printf '%s' "$SESSION" | python3 -c 'import json,sys; print(json.load(sys.stdin)["session_id"])')
```

发送 SSE 问答：

```bash
curl -N -X POST "http://127.0.0.1:8000/v1/sessions/$SESSION_ID/turns" \
  -H 'content-type: application/json' \
  -d '{"question":"What is shown in the video?","max_tokens":32,"temperature":0.1}'
```

## 最终端到端验收

在两个真实 worker 和网关都启动后，执行一键验收：

```bash
python3 \
  scripts/final_e2e_acceptance.py \
  --base-url http://127.0.0.1:8000 \
  --video data/videos/stage7_smoke_red.mp4 \
  --expected-workers 2 \
  --concurrency 4
```

脚本覆盖 readiness、视频上传、两轮 SSE、session affinity、APC 指标、四路并发和 Prometheus 指标。发布结构与最终验收结果见历史记录 [`docs/stage12_release.md`](docs/stage12_release.md)。

## 双 worker 并发压测

```bash
python3 \
  scripts/stage10_concurrency_probe.py \
  --base-url http://127.0.0.1:8000 \
  --video-id "$VIDEO_ID" \
  --requests 4 \
  --max-tokens 8
```

压测报告会记录 wall time、session 分配、SSE worker、queue wait、APC 计数和 readiness。

## LongVideoBench 与 Video-MME 统一评测

评测脚本位于 [`benchmarks/run_unified_eval.py`](benchmarks/run_unified_eval.py)。它复用 Gateway 的 SSE 接口，把多选题准确率、客户端 TTFT、APC / multimodal cache、queue wait 和 `nvidia-smi` 显存采样写入同一份 `results.jsonl`，并生成 `summary.json` 和 `report.md`。

公开数据集不会自动下载。完整数据准备、独立 session 与 per-video 多轮 cache 两种模式，以及指标解释见 [`docs/benchmark_eval.md`](docs/benchmark_eval.md)。

## 观测接口

```bash
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz
curl http://127.0.0.1:8000/metrics
```

单槽旧配置在独占 worker 时可用计数器差分估计命中量。并发配置按请求 ID 读取 vLLM 返回的命中 token，缺失时留空。两个 worker 不共享 KV cache 或 multimodal encoder cache，故障切换会带来缓存重新预热。

## 高清视频交互验证

真实 worker 示例配置支持直接上传最长 600 秒、最大 512 MiB 的 720p 或 1080p 视频。需要带 libx264 的 FFmpeg。同一会话固定使用一份全局视频。10 分钟 16:9 高清输入默认取 64 帧，分辨率为 448 × 252，消耗 4,608 个视觉 tokens。相邻帧间隔约 9.4 秒，短时动作可能漏掉。

### 按提问时间提取局部片段

直接询问「02:28 到 02:34，合影里有几个人？」或「09:45 画面里有什么？」。网关按时间从原片提取细节，单时间点使用约 4 秒的窗口。点击回答下方的时间标签可跳转到原片。页面会显示全局和局部视觉 tokens、片段提取时间、TTFT 与 APC。

### 复用局部片段和跨轮比较

1. 提问「02:31 画面有几个人？」后直接问「他们穿什么颜色？」，网关会沿用这段画面。再次输入相同时间也可命中片段缓存。
2. 再问「00:01 到 00:02 的合影有几人？」。选择「比较两段」或直接问「刚才两组哪组人多？」。第一段和第二段按提问顺序排列。
3. 选择「全片」可退出局部追问。页面展示最近两个时间范围，点击即可在原片中核对。自动判断依赖关键词，范围不符时可手动选择。

全局加局部合计最多 6,912 个视觉 tokens。双片段比较各分配一半局部预算。真实 worker 示例配置在提取第二个不同片段时开始后台生成两份比较副本。首次比较可跳过现场缩放，仍需处理变化的视觉前缀。页面分别显示预生成命中、等待预生成和后续缓存命中。可将 `context.comparison_prefetch` 改为 `always` 逐段预生成，或用 `disabled` 关闭。模型仍可能数错人数、混淆片段或沿用先前的错误回答。配置与返回字段详见[接口文档](docs/api.md#局部片段缓存和跨轮记忆)。

另可通过 [比较片段 KV 前缀预计算](docs/api.md#比较片段-kv-前缀预计算) 试验利用用户思考时间提前构建双片段 KV。默认 `context.comparison_prefix: disabled`。先以 `reorder` 核对问题后置对准确率的影响，再用 `precompute` 观测命中量、首字延迟和额外 GPU 工作。

可选 [成本感知预计算](docs/api.md#成本感知的比较片段预计算) 使用 `context.comparison_prefix: cost_aware`，根据同一 worker 已完成的会话、提问间隔、竞争流量及 KV 余量决定是否预计算。指标不足时跳过后台工作。

使用 [前台优先的分段预计算](docs/api.md#前台优先的分段预计算) 时，将 `context.comparison_prefix` 设为 `preemptible`。后台先生成第一段的比较前缀，如果有前台请求到达就把第二段留给真实问答。已有 worker 无需重启，修改配置后需启动使用该配置的网关进程。

已有 worker 运行时，可在仓库根目录构建真实模式页面并单独启动网关。首次安装前端依赖请先在 frontend 中运行 npm ci。

```bash
(cd frontend && VITE_USE_MOCK=false npm run build -- --outDir ../dist/prefetch)
PYTHONPATH=src VIDEOQA_CONFIG=configs/server91-real-dual.yaml \
  VIDEOQA_FRONTEND_DIST=dist/prefetch \
  python3 -m uvicorn \
  videoqa.api.app:app --host 127.0.0.1 --port 8004
```

从客户端运行 `ssh -N -L 127.0.0.1:18084:127.0.0.1:8004 user@server` 后打开 `http://127.0.0.1:18084/`。每个 Gateway 只管理自己的内存会话和并发槽位。使用旧版差分指标时，应保证该 worker 仅处理这一条请求。

## 前台请求与连续批处理

[单卡独立示例](configs/server91-batching.yaml) 将 Gateway 槽位数和 vLLM 的 `max_num_seqs` 都设为 4，使用 2048 token 的 Chunked Prefill 预算。现有启动配置保持原值。在 GPU 1 已空闲时才运行该示例，端口为 18192 和 18085。不要与占用同一块卡的生产 worker 同时启动。

先在项目根目录查看 worker 命令，按输出的 GPU 环境变量和命令在终端启动。确认健康后在另一终端启动网关。

```bash
python scripts/print_worker_plan.py configs/server91-batching.yaml
# Worker 就绪后执行
curl -fsS http://127.0.0.1:18192/health
VIDEOQA_CONFIG="$PWD/configs/server91-batching.yaml" HOST=127.0.0.1 PORT=18085 bash scripts/run_gateway.sh
```

网关和 worker 需要分别使用该配置启动。只改 Gateway YAML 无法改变已运行引擎的批处理参数。详见[调度和指标边界](docs/worker_protocol.md)及 [SSE 字段](docs/api.md#apc-and-multimodal-cache-fields)。

## 保护正在生成的回答

[解码感知示例](configs/server91-decode-aware.yaml) 为视频准备保留四个网关槽，真实 worker 使用两路序列和 8192 token 的分块预算。网关在预检完成后决定是否暂缓提交长输入。已有配置默认沿用连续批处理。请先阅读[参数及适用范围](docs/worker_protocol.md#解码感知准入)。

在 GPU 1 和端口 18192、18085 均空闲时，可在项目根目录执行以下命令。先按第一行输出的环境与命令启动 worker，健康检查成功后启动一个独立网关。

```bash
python scripts/print_worker_plan.py configs/server91-decode-aware.yaml
curl -fsS http://127.0.0.1:18192/health
VIDEOQA_CONFIG="$PWD/configs/server91-decode-aware.yaml" HOST=127.0.0.1 PORT=18085 bash scripts/run_gateway.sh
```

做配对测试时固定 worker 参数和输入，只切换网关的 `routing.prefill_admission`。高负载下同时记录原会话和新会话的首字、完整回答时间、每 token 生成耗时与总吞吐。SSE 的 `metrics.timing` 会返回准入等待和原因，详见[指标定义](docs/api.md#apc-and-multimodal-cache-fields)。

## 让高命中追问与解码并行

[Cache-Aware Decode Scheduling](configs/server91-cache-aware.yaml) 使用相同的两路 worker，并在网关估算补算量。例如，7,000 个输入 tokens 中有 6,944 个匹配最近成功前缀时，预计还需处理 56 个。若已有回答在输出，网关可以提前提交这条追问。vLLM 决定实际批次和缓存命中。

按上一节启动流程将配置文件换成 `configs/server91-cache-aware.yaml`。该配置用于单网关独占的 Qwen2.5-VL worker。请核对 APC 已开启、块大小为 16、KV 池至少 30,000 tokens，并启用请求级指标。检查追问返回的 `metrics.cache.predicted_prefill_tokens`、`actual_prefill_tokens` 和 `fast_path`。参见[预测限制与回退规则](docs/worker_protocol.md#按缓存预测放行追问)。需要恢复普通批处理时将 `routing.prefill_admission` 改为 `continuous` 并重新加载网关配置。
