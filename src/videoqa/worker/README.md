# Worker adapter

默认配置使用 Mock。将 `VIDEOQA_CONFIG` 指向真实配置前，先单独启动对应的 vLLM 实例。网关启动脚本只启动网关。参见[单卡和双卡操作说明](../../../docs/operations.md#接入真实-vllm)。

- `launcher.py` 生成启动参数和 `CUDA_VISIBLE_DEVICES`。
- `client.py` 调用健康检查和 OpenAI 兼容接口，将流式回复转换为网关事件，并保留全片前缀与局部片段的顺序。
- `protocol.py` 定义内部请求和响应。
- 网关至少连接一个就绪的 worker 即可接受请求。排查双卡部署时，请核对 `/readyz` 中的完整列表。

[请求协议](../../../docs/worker_protocol.md) · [浏览器验收](../../../frontend/README.md#live-vllm-acceptance)
