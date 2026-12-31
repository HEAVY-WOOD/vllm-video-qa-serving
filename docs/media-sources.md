# Framewise 演示素材来源

[操作演示](demo.md) · [返回首页](../README.md)

## 随仓库提供的素材

| 文件 | 制作方式与使用范围 |
| --- | --- |
| [orbit.mp4](media/framewise/orbit.mp4) | 为项目用程序渲染的虚构行星、环和星空。36 秒，无音轨，没有使用航天机构影像、人物、第三方纹理或音乐。可下载作为浏览器验收输入。 |
| [framewise.mp4](media/framewise/framewise.mp4)、[preview.gif](media/framewise/preview.gif) | 在本项目界面中上传上述样片并录制真实 Qwen2.5-VL-7B-Instruct 流式问答。实录加了操作提示和光标高亮，动图节选比较与推理详情。模型生成的名称和描述可能有误。 |
| [recovery.mp4](media/framewise/recovery.mp4)、[recovery.png](media/framewise/recovery.png) | 在 v0.3.1 工作台与网关上录制。测试程序模拟模型回复并主动截断一次上游流。使用同一原创样片，附加演示标记、步骤提示与点击高亮，无音轨。 |
| [architecture.svg](media/framewise/architecture.svg) | 按仓库请求流程绘制的矢量图。浏览器、单进程网关、双副本推理服务分列展示。 |
| welcome、workspace、compare、inspector 四张 PNG | 取自 v0.3.0 真实演示的同次浏览器操作。欢迎页的陶艺示例为模拟交互，后续三张图展示真实推理。 |
| [clay.png](../frontend/src/assets/clay.png)、[图标](../frontend/src/assets/mark.svg)、[上传插画](../frontend/src/assets/upload.svg) | 陶艺示例使用为项目生成的 AI 概念静帧。两份 SVG 由项目绘制。 |

以上项目自制素材随[仓库许可](../LICENSE)提供，适用范围限于项目有权许可的内容。模型权重不随项目分发。使用其他视频制作公开报告时，请单独核实来源、人物肖像及音轨权限。

## 旧版素材核查

早期内部测试片段来自 NASA 的 [STS-125 哈勃维修任务影像](https://science.nasa.gov/svs/hubble-archive-servicing-mission-4-sts-125/)，文件为 `GSFC_20090731_HST_m001.webm`，截取 09:24 至 19:14 并移除音轨。此前的「空间站」描述有误。

[NASA 媒体使用指南](https://www.nasa.gov/nasa-brand-center/images-and-media/)区分事实性或教育性使用与产品宣传。可辨识人员、标识及暗示背书的使用有额外限制。未找到覆盖本项目产品展示的专项许可。v0.3.0 排除了原片、截取片段以及含该影像的旧录屏、动图和截图。

## 校验文件

在仓库根目录运行 `sha256sum docs/media/framewise/{orbit,framewise}.mp4`。本次样片和操作实录的 SHA-256 分别为

```text
0cbff8184cca45063337b94f5156bc4ea7d4b338efac126c23939e7f579d954a  docs/media/framewise/orbit.mp4
7567882e21483050eb51b933410096c81b20d75b54e9c44d11263c3e6754d5eb  docs/media/framewise/framewise.mp4
```
