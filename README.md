<h1 align="center"><img src="frontend/src/assets/mark.svg" width="36" alt=""> Framewise</h1>

<p align="center">
  <strong>可自部署的视频多轮问答工作台</strong><br>
  选中一段画面连续追问，或并排回放两个片段。
</p>

<p align="center">
  <a href="docs/media/framewise/framewise.mp4"><strong>▶ 40 秒实录</strong></a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/operations.md#接入真实-vllm">部署指南</a> ·
  <a href="docs/api.md">API</a>
</p>

[![Framewise 工作台并排回放橙色带环行星和蓝白行星，右侧回答附有两个原片时间范围](docs/media/framewise/compare.png)](docs/demo.md#对照-a-和-b)

上图对比了[同一段视频](docs/media/framewise/orbit.mp4)中 `00:10` 的行星光环和 `00:28` 的蓝白纹理。点击回答中的时间标签即可跳回原片。

## 快速开始

### 本地体验

安装 Node.js 22.13+ 和 npm，在仓库根目录运行以下命令。此模式无需 GPU 或模型权重。

```bash
cd frontend
npm ci
VITE_USE_MOCK=true npm run dev
```

打开终端显示的地址，选择 **体验示例 → 比较这两段 → 推理详情**。内置陶艺示例使用静帧和模拟回答。也可以用本机 MP4 试用时间轴，视频留在浏览器端。

### 接入 vLLM

按[部署指南](docs/operations.md#接入真实-vllm)启动 Qwen2.5-VL 7B 和网关。页面显示 **真实推理** 后，上传视频即可连续提问。示例配置支持最长 10 分钟、最大 512 MiB 的视频。

真实推理会将原片保存在服务器上。服务没有内置身份认证，请在受控环境中使用。

## 片段回看与比较

回看录屏教程时，可以并排查看修改前后的设置面板，核对选项变化。

1. **定位画面**　在修改前暂停，点击「询问当前画面」。输入框会自动填入时间戳。输入问题并发送，后续可用「刚才那段」继续追问。
2. **对比变化**　跳到修改后的画面，同样提问一次。点击「比较这两段」得到对比回答，再点「同步播放」，两个片段就会从各自的起点播放。
3. **回到原片**　点击任一画面查看前后过程。切换到其他片段后，仍可从旧回答的「复看对比」恢复当时的两个窗口。

[完整操作演示](docs/demo.md) · [下载 36 秒样片](docs/media/framewise/orbit.mp4) · [对照原片核实模型回答](docs/known_issues.md#双片段反向比较)

## 推理服务

[![一次视频追问从浏览器经 FastAPI 网关到 vLLM 副本，再以 SSE 返回浏览器的完整路径](docs/media/framewise/architecture.svg)](docs/architecture.md)

- **跨轮复用**　网关保留最近两个片段，优先将追问发给原模型副本。打开「推理详情」可分别查看片段文件来源和 vLLM 前缀缓存命中量。[长视频七轮记录](docs/gpu-validation.md#长视频的七轮问答)
- **流式恢复**　上游提前结束时，网关保留此前成功的问答和片段。点击「重试」重新生成，未完成的回答不会进入下一轮上下文。[20 秒中断演示，模拟回复](docs/media/framewise/recovery.mp4)
- **并发调度**　默认使用连续批处理。在一次单卡回放中，启用缓存感知调度后，生成对比回答时的停顿减少了，新视频的首问等待时间则更长。[单卡对照与取舍](docs/gpu-validation.md#片段比较与视频首问争用同一张卡)

## 文档与贡献

[系统架构](docs/architecture.md) · [API 与流式事件](docs/api.md) · [监控指标](docs/operations.md#观测接口) · [已知问题](docs/known_issues.md)

[贡献指南](CONTRIBUTING.md) · [更新记录](CHANGELOG.md) · [素材来源](docs/media-sources.md) · [MIT 许可](LICENSE)
