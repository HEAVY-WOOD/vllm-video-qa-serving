# 第七阶段真实 worker 记录

## 成功配置

单个 worker-0 已在 GPU0 和 8101 端口启动，使用：

- Qwen2.5-VL-7B-Instruct
- vLLM 0.31.0
- bfloat16
- tensor parallel size 1
- prefix caching enabled
- enforce eager
- max model len 8192
- max num seqs 1
- GPU memory utilization 0.82
- allowed local media path 为项目视频目录

实际健康检查：

```text
GET http://127.0.0.1:8101/health -> HTTP 200
```

模型列表确认 served model name 为：

```text
qwen2.5-vl-7b-instruct
```

## OOM 修正

第一次使用默认 max sequence length 128000 和 GPU memory utilization 0.90 启动失败。视觉模块 warmup 还需要约 1.09 GiB，而 GPU0 只剩约 0.89 GiB。

第二次加入：

```text
--enforce-eager
--max-model-len 8192
--max-num-seqs 1
--gpu-memory-utilization 0.82
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
```

worker 成功启动，GPU0 当前约使用 18.5 GiB，剩余约 5.6 GiB。

## 视频问答冒烟

使用 2 秒、320x240、8 FPS 的 H.264 视频，画面为白底红色矩形。

通过 OpenAI-compatible API 返回：

```text
The visible object is a red rectangle.
```

通过 gateway session route 也返回相同回答，并输出：

- meta
- token
- metrics
- done

## 当前进程

只运行 worker-0。worker-1 未启动，8102 未监听。
