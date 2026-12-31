<h1 align="center"><img src="frontend/src/assets/mark.svg" width="36" alt=""> Framewise</h1>

<p align="center"><strong>基于 vLLM 的长视频问答工作台</strong></p>

<p align="center">
  <a href="docs/demo.md">看演示</a> ·
  <a href="#先试一遍">无 GPU 体验</a> ·
  <a href="docs/operations.md#接入真实-vllm">接入 vLLM</a> ·
  <a href="docs/api.md">API</a> ·
  <a href="docs/architecture.md">架构</a>
</p>

[![Framewise 实录，点击比较这两段，同步播放 00:10 和 00:28 附近的画面并查看本轮推理详情](docs/media/framewise/preview.gif)](docs/demo.md)

<p align="center">
  <a href="docs/media/framewise/framewise.mp4"><strong>▶ 40 秒实录</strong></a> ·
  <a href="docs/media/framewise/orbit.mp4">下载示例视频</a> ·
  <a href="docs/media/framewise/workspace.png">工作台</a> ·
  <a href="docs/media/framewise/compare.png">片段比较</a> ·
  <a href="docs/media/framewise/inspector.png">推理详情</a>
</p>

上传一次视频，就能连续提问。点击回答里的时间标签，回到原片核对细节。想看两个时刻有什么不同？在这段 36 秒的原创行星动画中，分别问过 **00:10** 和 **00:28** 后，点击「比较这两段」，就能并排播放相隔 18 秒的画面。

## 先试一遍

只需 Node.js 22.13+ 和 npm。在仓库根目录运行以下命令，打开终端显示的本地地址。

```bash
cd frontend
npm ci
VITE_USE_MOCK=true npm run dev
```

选择 **体验示例 → 比较这两段 → 推理详情**。内置陶艺示例使用两张静帧和模拟回答。也可以选择自己的 MP4 试用播放和时间轴，浏览器 Mock 模式下文件留在本机。

| 你想做什么 | 从这里开始 |
| --- | --- |
| 分析自己的视频 | [启动单卡或双卡 vLLM](docs/operations.md#接入真实-vllm)，打开网关页面，确认「真实推理」后选择视频。示例配置支持最长 10 分钟、最大 512 MiB。 |
| 接入自己的应用 | [先用 Mock 网关联调](docs/operations.md#无-gpu-快速体验)，再用 [curl 上传、创建会话和接收 SSE](docs/operations.md#端到端请求)。 |
| 复现真实请求 | [逐步演示与实测记录](docs/demo.md) · [浏览器回归测试](frontend/README.md#live-vllm-acceptance) |

## 一次追问，模型看到了什么？

[![左侧同步回放两个片段，右侧显示当前问题的输入预算、首字延迟和前缀缓存估算](docs/media/framewise/inspector.png)](docs/media/framewise/inspector.png)

**先看全片，再补细节。** 全片采样能覆盖长视频，但可能跳过几秒钟的动作。在这次演示中，网关从全片取了 64 帧。问「00:28 这颗行星表面有哪些颜色？」时，网关会从原片取出 `00:26–00:30`，把这 4 秒的局部画面和全片上下文一起交给模型。时间标签标出送入模型的范围，方便你检查回答。

**把两段画面放进同一个上下文。** 网关记住最近两个不同的片段，按提问顺序标记 A、B。两段平分局部视觉预算，第二段出现后即可预生成比较用的视频副本。播放时两边从各自的起点开始，较短的一段结束时一起暂停。[片段缓存与预算](docs/api.md#局部片段缓存和跨轮记忆)

**看清每轮的推理成本。** FastAPI 网关把同一会话优先送到同一个 vLLM worker，让自动前缀缓存（APC）有机会复用全片前缀。在录屏的第 4 轮，全片占 4,608 个视觉 token，两个片段合计占 2,288 个。打开「推理详情」可以核对输入预算、首字延迟和缓存来源。APC 命中率描述整个输入前缀，无法单独反映视觉编码的复用情况。[请求路径](docs/architecture.md) · [缓存感知调度与实测取舍](docs/cache_replay.md)

## 实机记录

录屏后，我们用两个会话交换 A、B 的提问顺序，核对时间标签和画面是否一起换序。每个会话绑定一个独立的 Qwen2.5-VL-7B-Instruct 实例，各用一张 RTX 3090。两次双片段比较的网关首字延迟分别为 **1,067 ms** 和 **745 ms**。这两次请求使用了预热缓存，完整耗时和测试条件见[实测记录](docs/demo.md#正序与逆序核对)。

模型可能把虚构行星当成真实天体，也可能在反向比较时把 A、B 的内容说反。请点击时间标签核对原片。[已知问题及处理方法](docs/known_issues.md)

真实模式会把视频上传至网关，默认服务未启用身份认证，建议仅在本机或受控环境中使用。

[部署与调优](docs/operations.md) · [接口字段](docs/api.md) · [公开数据集评测](docs/benchmark_eval.md) · [贡献指南](CONTRIBUTING.md) · [版本说明](docs/releases/v0.3.1.md) · [更新记录](CHANGELOG.md) · [素材说明](docs/media-sources.md) · [MIT](LICENSE) · [CI](https://github.com/HEAVY-WOOD/vllm-video-qa-serving/actions/workflows/ci.yml)
