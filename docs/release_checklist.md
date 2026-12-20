# GitHub 发布前检查清单

## 代码和测试

- [x] `src/`、`tests/`、`scripts/` 已纳入发布范围。
- [x] Python 3.10、3.11、3.12 的 GitHub Actions workflow 已配置。
- [x] Python 编译检查通过。
- [x] 标准库 regression suite 通过。
- [x] wheel 构建通过。
- [x] 真实模型不在 CI 中自动加载。

## 服务验收

- [x] worker-0 `/health` 返回 200。
- [x] worker-1 `/health` 返回 200。
- [x] gateway `/readyz` 列出两个 ready worker。
- [x] 视频上传和 ffprobe 元数据探测通过。
- [x] 两轮 SSE 问答通过。
- [x] 同一 session 的 worker affinity 通过。
- [x] prefix cache 和 multimodal cache 指标出现在 SSE metrics 事件。
- [x] 四路并发请求全部成功。
- [x] worker-1 故障后 session spillover 到 worker-0。
- [x] worker-1 恢复后双 worker readiness 恢复。

## 发布卫生

- [x] 运行日志、视频样本、metadata 和构建目录被 `.gitignore` 排除。
- [x] 未发现私钥、访问令牌或密码文件。
- [x] README 包含安装、启动、验收和停止命令。
- [x] 架构图和阶段报告已更新。
- [ ] 配置远程 GitHub `origin`。
- [ ] 推送 commit 和 tag。
- [ ] 创建 GitHub Release 并填写真实仓库地址。

## 已知限制

- 91 服务器环境没有 pytest，在线回归使用标准库 `unittest`。
- APC 指标采用 worker Prometheus counter 前后差值，在每 worker 并发为 1 时近似请求归因。
- 两个 vLLM worker 不共享 KV cache 或 multimodal encoder cache。
