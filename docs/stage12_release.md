# 第十二阶段发布与最终验收

## 发布结构

项目现在包含：

```text
.github/workflows/ci.yml     GitHub Actions
src/videoqa/py.typed         PEP 561 包标记
MANIFEST.in                  sdist 文件清单
Makefile                     compile/test/package 入口
CHANGELOG.md                 版本变更记录
CONTRIBUTING.md              本地检查和 PR 约定
scripts/run_regression.sh    标准库回归入口
scripts/final_e2e_acceptance.py
                             在线双 worker 验收入口
docs/architecture.md         Mermaid 架构图
docs/stage11_benchmark_report.md
                             双 worker 压测报告
```

GitHub Actions 在 Python 3.10、3.11 和 3.12 上执行以下步骤：

1. 安装 ffprobe。
2. 安装项目和测试依赖。
3. 编译 `src`、`scripts` 和 `tests`。
4. 执行标准库 regression suite。
5. 执行完整 pytest 测试树。

真实 vLLM worker 不在 CI 中启动。CI 只验证网关、协议、路由、SSE 和指标逻辑，GPU 验收留在 91 服务器。

## 最终在线验收

执行命令：

```bash
cd /home/yaofuming/DEV/vllm-video-qa-serving
/home/yaofuming/DEV/learn-agent-cache-routing/.venv/bin/python \
  scripts/final_e2e_acceptance.py \
  --base-url http://127.0.0.1:8000 \
  --video data/videos/stage7_smoke_red.mp4 \
  --expected-workers 2 \
  --concurrency 4
```

验收脚本覆盖：

- `/readyz` 双 worker readiness
- 视频上传和 `ffprobe` 元数据链路
- session 创建
- 两轮 SSE 问答
- 同一 session 的 worker affinity
- prefix cache 和 multimodal cache metrics
- 四路并发请求
- queue wait 和 active request Prometheus 指标

最终一次实测结果：

```text
status=accepted
ready_workers=worker-0,worker-1
first turn=200, worker-0
second turn=200, worker-0
second-turn prefix_hit_ratio=0.9302
second-turn mm_cache_hit_ratio=1.0
concurrency_requests=4
concurrency_wall_ms=433.0
```

随后又执行了一次故障切换验收。停止 worker-1 后，网关仍返回 200 readiness，原 worker-1 session 成功切换到 worker-0，`recovery_count=1`。worker-1 已恢复，最终两个 `/health` 均为 200。

## 发布边界

当前目录还没有绑定远程 GitHub 仓库，也没有执行 `git push`。仓库 URL 和作者信息需要在发布前由项目维护者补充。项目本身已经具备 workflow、包元数据、变更记录、贡献说明和可复现命令。
