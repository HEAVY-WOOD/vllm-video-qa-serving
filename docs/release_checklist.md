# Framewise v0.3.1 发布检查清单

**状态为本地发布候选。** 记录适用于以 v0.3.0（`aa4a71e`）为基线的独立副本。代码审查、离线 CPU 验证和第三阶段的实机结果分开记录。远端检查、合并、标签和 Release 仍待执行。

[版本说明](releases/v0.3.1.md) · [已知问题](known_issues.md) · [更新记录](../CHANGELOG.md) · [候选目录](project_tree.txt) · [素材来源](media-sources.md)

## 本地代码审查

- [x] 确认原始工作区、备份、独立候选及实机验收记录的指纹。按明确变更清单生成补丁，在干净基线重放并逐文件比对。
- [x] 检查 Worker 流结束标记、空白内容、错误事件、错误 ID、异常截断及错误信息脱敏。接受省略 finish_reason 的有效流，不自动续写。
- [x] 检查服务端发送 done 的提交边界。断开或失败后验证原历史、片段和视频引用，确认释放上游响应、会话锁、Worker 槽位、准入状态与片段引用。
- [x] 比对五种真实部署配置生成的六条 Worker 命令、环境、默认请求及 OpenAPI。除版本外与基线一致。运行时与前一阶段实机验收副本保持一致，未引入实验模块。
- [x] 对照旧版复现空答、截断、断连和失效片段。记录已知的反向比较错配、单槽计数快照缺失、上次错误信息保留及启动显存风险。
- [x] 检查变更范围、文档链接、脚本语法与可执行位、演示素材指纹、常见凭据和私有路径。模式检查不能排除全部风险。

## CPU 及浏览器验证

| 项目 | 候选结果 |
| --- | --- |
| Python 3.10、3.11、3.12 | 各运行编译、3 项 unittest 和 255 项 pytest。unittest 包含在 pytest 中，不重复计数。每个环境保留一条 TestClient 弃用提示。 |
| 有针对性的 9 项旧版对照 | 旧版 8 项失败、1 项通过。候选版 9 项通过。它们是特选故障场景，不代表线上错误率。 |
| Node 22 与 Chrome | 27 项 Vitest、TypeScript、生产构建及 5 组浏览器检查通过。覆盖流提前结束、显式错误和保留原请求的重试。 |
| 打包 | 从干净补丁重放目录构建 sdist，从解包源码构建 wheel。在解包目录复测三版 Python，独立安装 wheel 并验证 OpenAPI、就绪状态和 Mock 问答。前端和配置随源码分发，wheel 只包含 Python 包和元数据。 |
| 版本与说明 | Python 包、OpenAPI、前端和锁文件均为 0.3.1。按标签工作流规则提取 CHANGELOG 中唯一的当前版本段落。 |

在仓库根目录和独立 Python 环境中运行。浏览器回归需要 Node 22、支持 H.264 的 Chrome 和带 libx264 的 FFmpeg。若浏览器位于其他路径，设置 CHROME_BIN。

```bash
python -m pip install -e '.[test]'
python -m compileall -q src scripts tests benchmarks
python -m unittest discover -s tests/regression -p 'test_*.py' -v
python -m pytest -q tests
(cd frontend && npm ci && npm test && VITE_USE_MOCK=false npm run build && npm run test:interaction)
git diff --check
```

## 实机记录的适用范围

第三阶段已在单卡与双副本下执行真实问答、SSE 主动断连与重试、轮间故障切换、同会话串行化、缓存归因和片段记忆检查。性能对照共 140 对请求，另有 14 次主动断开后重试。详见[版本说明](releases/v0.3.1.md#验证范围)。本轮只复核原始记录并比较代码，不重复启动模型。修改推理、采样、调度或运行依赖后应重新执行相应实机检查。浏览器复测见[正反序操作](demo.md#用自己的视频复测)。

## 远端发布前仍需完成

- [ ] 审核当前提交范围、身份及关联邮箱，确认没有私有备份、数据、临时目录和未审查代码。记录最终提交 SHA。
- [ ] 经授权后推送候选分支，核对 GitHub Actions 的三个 Python 环境和 frontend 检查，包括 Chrome 及 FFmpeg 可用性。合并 main 后核对最终 SHA 对应的 CI。
- [ ] 确认发布说明披露已知问题。只在获准后为通过检查的提交创建并推送 `v0.3.1` 标签。现有 CI 标签任务会重新测试并自动创建 Release，避免手动重复创建。
- [ ] 核对标签目标、Release 正文、文档链接、全新克隆与部署验证。保留产物哈希与上一版的配置。
- [ ] 如有异常，排空请求并恢复 v0.3.0 网关、前端和配置。验证 readyz、首问、追问与 SSE，保留原始故障记录，不移动已发布标签。
