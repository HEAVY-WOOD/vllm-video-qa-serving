# 第八阶段端到端记录

## 运行状态

当前只运行：

- Gateway，监听 `127.0.0.1:8000`
- worker-0，监听 `127.0.0.1:8101`

worker-1 没有启动，8102 未监听。

Gateway 使用：

```text
configs/server91-real-single.yaml
```

## 端到端流程

已通过 Gateway 完成：

1. `POST /v1/videos`
2. `POST /v1/sessions`
3. 第一轮 `POST /v1/sessions/{id}/turns`
4. 第二轮 `POST /v1/sessions/{id}/turns`
5. SSE meta、token、metrics、done
6. `GET /metrics`

视频是 2 秒、320x240、8 FPS 的 H.264 白底红色矩形。

## APC 结果

在重启 worker-0 清空缓存后的冷启动对照中：

- 第一轮 prefix hit tokens 为 0
- 第二轮 prefix hit tokens 为 224
- 第二轮 prefix hit ratio 约为 0.865

这说明首轮视频多模态消息写入 session history 后，第二轮可以复用视频前缀。

如果 worker 不重启，后续 session 会继承 worker 进程内 prefix cache，因此首轮也可能出现命中。这是持久化缓存的正常表现。

## Multimodal cache

SSE 的 `metrics.cache` 还返回：

- `mm_cache_queries`
- `mm_cache_hits`
- `mm_cache_hit_ratio`

实测重复视频请求出现：

```text
mm_cache_queries=1
mm_cache_hits=1
mm_cache_hit_ratio=1.0
```

## 设计修正

此前每轮都把视频放在当前 user message 中，第二轮 prefix hit 为 0。现在改为：

- 第一轮把 video_url 和问题写入历史
- 后续轮次只发送文本问题
- 历史中的首轮多模态消息保留视频前缀

这使 APC 和 multimodal cache 的观测边界可以分开记录。
