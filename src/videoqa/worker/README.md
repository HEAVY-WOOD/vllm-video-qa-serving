# Real worker adapter

第五阶段只提供真实 vLLM worker 的配置、启动计划和 HTTP 协议适配层。

代码不会自动执行：

- vLLM 启动命令
- 模型加载
- 健康检查网络请求
- 真实视频问答请求

相关入口：

- `launcher.py` 生成 argv 和 `CUDA_VISIBLE_DEVICES`
- `client.py` 调用 `/health` 和 `/v1/chat/completions`
- `protocol.py` 定义内部请求和归一化响应

当前网关仍然使用 `MockWorker`。真实 worker 接入需要在后续阶段显式切换 runtime factory。
