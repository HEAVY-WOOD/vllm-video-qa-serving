# Changelog

## 0.3.1

- Keep the last successful conversation and clip selection when a stream is empty, contains only whitespace, ends before `[DONE]` or reports a worker error. Retry in the same session.
- Commit a turn once the gateway finishes sending its `done` event through ASGI. On an interrupted stream, release the upstream response, worker slot, admission state and clip references.
- Treat streamed text as provisional. An HTTP 200 response may end with an SSE `error` carrying `worker_error`. The gateway no longer returns raw upstream exceptions in that event.
- Keep the default 256-token limit, one foreground generation per turn, worker routing and APC attribution rules. CPU and browser regressions cover interrupted sends, queued follow-ups, cache usage and retry.
- Prefer per-request cache usage when available. Single-slot counter deltas can overstate token counts if the initial metrics scrape fails.
- The model can swap A and B in reverse-order comparisons even when both media inputs are correct. Check the original clips. See the [release notes](https://github.com/HEAVY-WOOD/vllm-video-qa-serving/blob/v0.3.1/docs/releases/v0.3.1.md).

## 0.3.0

- Try Framewise in a light, responsive workspace with a built-in pottery example or upload an MP4 to a real vLLM gateway.
- Jump from answers to the timeline, loop a selection, replay a historical comparison and play two clips in sync. Playback pauses when the tab is hidden.
- Ask follow-ups about a selected moment or return to the full video. Keep local visual evidence next to its question and label A/B clips in request order.
- Inspect each turn's latency, input budget, clip preparation and prefix cache estimates. Ignore unknown SSE events and reject mismatched session metadata.
- Reproduce the walkthrough with an original 36-second animation, a real inference recording and browser checks for simulated and live sessions. See [the demo](https://github.com/HEAVY-WOOD/vllm-video-qa-serving/blob/v0.3.0/docs/demo.md).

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
