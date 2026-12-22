# Changelog

## 0.2.0

- Upload a video, jump to timestamps and compare two recent clips in the React console.
- Bound video sampling and conversation history by a context budget. Reuse local clips and optionally warm comparison prefixes.
- Run concurrent sessions with continuous batching, decode-aware or cache-aware admission. Track request-level cache hits separately from predictions.
- Evaluate LongVideoBench and Video-MME with streaming performance metrics. See [the replay results](https://github.com/HEAVY-WOOD/vllm-video-qa-serving/blob/v0.2.0/docs/cache_replay.md) for workload-specific trade-offs.
- Run the gateway on loopback with a mock worker by default. Real-worker configs resolve local paths relative to the YAML. Set HOST explicitly for remote access.
- Test Python 3.10–3.12 and the Node 22 console in CI.

## 0.1.0

- Added video upload and ffprobe metadata probing.
- Added session affinity and SSE multi-turn answering.
- Added mock and real vLLM worker adapters.
- Added bounded worker spillover on health failure.
- Added prefix cache and multimodal cache observations.
- Added dual-worker concurrency probe and regression tests.
- Added GitHub Actions CI and a final end-to-end acceptance script.
