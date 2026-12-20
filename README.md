# vLLM Video QA Serving

面向长视频多轮问答的可运行服务项目。项目把视频上传、会话亲和性、SSE 多轮问答、真实 vLLM adapter、健康检查、故障切换和 APC 观测串成一个最小闭环。

## 能力概览

- 视频上传和 `ffprobe` 元数据探测
- session 创建和 worker affinity
- OpenAI-compatible vLLM 请求适配
- token delta 到 SSE 的流式转发
- 每 worker 并发槽位和 queue wait Prometheus 指标
- 单 worker 故障时的有界 spillover
- vLLM prefix cache 与 multimodal cache 观测
- 双真实 worker 端到端压测
- 不依赖 pytest 的标准库回归套件

架构说明和 Mermaid 图见 [`docs/architecture.md`](docs/architecture.md)。第十阶段实测记录见 [`docs/stage10_dual_worker.md`](docs/stage10_dual_worker.md)，第十一阶段报告见 [`docs/stage11_benchmark_report.md`](docs/stage11_benchmark_report.md)。

## 架构图

```mermaid
flowchart LR
    C[Client HTTP + SSE] --> G[Gateway FastAPI :8000]
    G --> U[VideoStorage + ffprobe]
    G --> S[SessionRegistry + affinity]
    G --> H[HealthMonitor]
    G --> Q[Per-worker semaphore]
    Q --> W0[worker-0 GPU0 :8101]
    Q --> W1[worker-1 GPU1 :8102]
    W0 --> V0[vLLM OpenAI API]
    W1 --> V1[vLLM OpenAI API]
    V0 --> M0[Qwen2.5-VL-7B + caches]
    V1 --> M1[Qwen2.5-VL-7B + caches]
    V0 -. Prometheus counter delta .-> O[APC and MM cache metrics]
    V1 -. Prometheus counter delta .-> O
    H -. unhealthy worker .-> S
    S -. bounded spillover .-> W0
    S -. bounded spillover .-> W1
```

## 环境要求

- Python 3.10 或更高版本
- FastAPI、httpx、PyYAML、Prometheus client 和 ffprobe
- 真实模式需要两张可独立运行 Qwen2.5-VL-7B-Instruct 的 GPU
- 91 服务器使用 vLLM 0.31.0 和两张 RTX 3090

安装项目依赖：

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
/home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/pip install -e .
```

## 本地 mock 模式

mock 模式不加载模型，适合接口和回归测试：

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
VIDEOQA_CONFIG=$PWD/configs/example.yaml ./scripts/run_gateway.sh
```

另开终端执行自动化回归：

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
PYTHON=/home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python \
  ./scripts/run_regression.sh
```

## 91 服务器双 worker 启动

启动脚本只负责网关。两个 vLLM worker 由下面的命令显式管理，避免网关隐式加载模型。

### 1. 环境检查

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
./scripts/preflight_91.sh
./scripts/print_worker_plan.py configs/server91-real-dual.yaml
```

### 2. 启动 worker-0

```bash
CUDA_VISIBLE_DEVICES=0 \
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
nohup /home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python \
  -m vllm.entrypoints.openai.api_server \
  --host 127.0.0.1 --port 8101 \
  --model /home/yaofuming/.cache/huggingface/hub/models--Qwen--Qwen2.5-VL-7B-Instruct/snapshots/cc594898137f460bfe9f0759e9844b3ce807cfb5 \
  --served-model-name qwen2.5-vl-7b-instruct \
  --tensor-parallel-size 1 --dtype bfloat16 \
  --gpu-memory-utilization 0.82 --max-model-len 8192 --max-num-seqs 1 \
  --enforce-eager --enable-prefix-caching \
  --allowed-local-media-path /home/yaofuming/DEV/vllm-video-qa-serving/data/videos \
  > data/logs/worker-0-stage11.log 2>&1 &
```

### 3. 启动 worker-1

```bash
CUDA_VISIBLE_DEVICES=1 \
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
nohup /home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python \
  -m vllm.entrypoints.openai.api_server \
  --host 127.0.0.1 --port 8102 \
  --model /home/yaofuming/.cache/huggingface/hub/models--Qwen--Qwen2.5-VL-7B-Instruct/snapshots/cc594898137f460bfe9f0759e9844b3ce807cfb5 \
  --served-model-name qwen2.5-vl-7b-instruct \
  --tensor-parallel-size 1 --dtype bfloat16 \
  --gpu-memory-utilization 0.82 --max-model-len 8192 --max-num-seqs 1 \
  --enforce-eager --enable-prefix-caching \
  --allowed-local-media-path /home/yaofuming/DEV/vllm-video-qa-serving/data/videos \
  > data/logs/worker-1-stage11.log 2>&1 &
```

检查两个 worker：

```bash
curl -i http://127.0.0.1:8101/health
curl -i http://127.0.0.1:8102/health
```

### 4. 启动网关

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
VIDEOQA_CONFIG=$PWD/configs/server91-real-dual.yaml \
  nohup ./scripts/run_gateway.sh > data/logs/gateway-stage11.log 2>&1 &
curl -sS http://127.0.0.1:8000/readyz
```

期望看到两个 ready worker：

```json
{"status":"ok","component":"gateway","detail":"worker_mode=real; ready_workers=worker-0,worker-1"}
```

## 端到端请求

上传视频：

```bash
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
cd /home/yaofuming/DEV/vllm-video-qa-serving
/home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python \
  scripts/final_e2e_acceptance.py \
  --base-url http://127.0.0.1:8000 \
  --video data/videos/stage7_smoke_red.mp4 \
  --expected-workers 2 \
  --concurrency 4
```

脚本覆盖 readiness、视频上传、两轮 SSE、session affinity、APC 指标、四路并发和 Prometheus 指标。发布结构与最终验收结果见 [`docs/stage12_release.md`](docs/stage12_release.md)。

## 双 worker 并发压测

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
/home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python \
  scripts/stage10_concurrency_probe.py \
  --base-url http://127.0.0.1:8000 \
  --video-id "$VIDEO_ID" \
  --requests 4 \
  --max-tokens 8
```

压测报告会记录 wall time、session 分配、SSE worker、queue wait、APC 计数和 readiness。

## 观测接口

```bash
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz
curl http://127.0.0.1:8000/metrics
```

APC 指标使用选中 worker 的 vLLM counter 前后差值计算。当前配置把每个 worker 的并发限制为 1，因此指标标注为 `worker_counter_delta_single_concurrency`。两个 worker 不共享 KV cache 或 multimodal encoder cache，故障切换会带来缓存重新预热。

## 停止服务

```bash
pkill -f 'uvicorn videoqa.api.app:app' || true
pkill -f 'vllm.entrypoints.openai.api_server.*--port 8101' || true
pkill -f 'vllm.entrypoints.openai.api_server.*--port 8102' || true
```

项目没有引入 Redis、Kafka、Ray、Kubernetes，也没有启动第三个 worker。
