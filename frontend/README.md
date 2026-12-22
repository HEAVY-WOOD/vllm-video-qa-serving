# Framewise · Video QA Console

With Node 22.13+ installed, run these commands in this directory.

```sh
npm ci
npm test
npm run build
VITE_USE_MOCK=true npm run dev
```

## Try the workspace without a GPU

- Choose **体验示例** to open the pottery example with three preloaded
  turns. Select **比较这两段** to stream the fourth answer. Click the
  time chips to revisit a window or **推理详情** to inspect that turn.
  Escape returns to the conversation.
- The example uses two AI-generated concept stills and a simulated
  timeline. All example answers and metrics are fixtures. It stays local
  even when the gateway adapter is enabled.
- In browser Mock mode, select a short local MP4. Check playback, ask
  about two different times, then compare the clips. The browser reads
  file metadata and previews the original video locally. Mock answers
  do not analyze your footage. Stop an answer and retry to test recovery.

## Follow a moment across turns

- Click a timestamp in chat, a timeline marker or a reference in **推理详情** to seek the original. Drag the timeline or use its arrow keys. For local video, **循环此段** replays the chosen window.
- Ask about `00:01 到 00:03` and `00:08` in separate turns on a 12-second video. Choose **双片段比较** to scrub or play the muted views at the same offset from their respective starts. Playback stops at the shorter window. Click a view to return to the original. The pottery example only supports stills.
- **比较这两段** submits a suggested question when the input is empty. **复看对比** restores the pair from an earlier reply, even after the recent windows change. Only completed turns update the recent list. The gateway accepts pairs of whole-second ranges or pairs of points. If an older custom-length window and a fractional end-of-file window cannot be expressed together, the composer asks for two new points.
- In automatic mode a selected reference scopes an ordinary follow-up. A new timestamp takes precedence, including from comparison mode. **全片** explicitly switches off local focus. Clearing a selection restores automatic context, which may still use the most recent window.
- Use the arrows in **推理详情** to inspect turns with metrics. **技术详情** shows the actual submitted question (including explicit time ranges for historical selections), per-request IDs and cache observations. Missing measurements display as an em dash. A retry resends the submitted question and focus mode.

## Browser regression

Run `npm run test:interaction` after `npm ci`. The test uses `playwright-core`, an installed Chrome with H.264 playback and `ffmpeg` with libx264. Override the default `/usr/bin/google-chrome` with `CHROME_BIN` if needed.

The runner generates a 12-second MP4, builds both client variants in a temporary directory and intercepts HTTP in the browser. It checks responsive layouts, playback, history, cancellation, retries and simulated gateway SSE without a running service or GPU. It leaves `dist` unchanged.

## Gateway adapter

Use
`VITE_USE_MOCK=false npm run dev` to proxy uploads, session creation and
streaming turns to a gateway listening on 127.0.0.1 port 8000. The gateway
selects its own mock or vLLM backend. For a same-origin deployment, build
with `VITE_USE_MOCK=false npm run build` and set the gateway environment
variable `VIDEOQA_FRONTEND_DIST` to the absolute path of this directory's
`dist` folder.

Preview uses the original local file. Ask about a timestamp, revisit a
recent clip or compare two windows. The gateway reports timing and cache
observations over [SSE](../docs/api.md). Client tests cover upload,
session creation, streamed UTF-8, comparison requests and error handling.

## Live vLLM acceptance

This opt-in check uploads real footage and consumes GPU time. It requires a
real-mode gateway with local clip memory enabled, idle workers, Chrome and a
video that Chrome can decode. Keep the report outside the checkout. It
contains the questions, model answers, screenshots and request identifiers.

From the repository root, with the configured workers already running,
serve a separate local build without replacing the deployed console.

```sh
export VIDEOQA_FRONTEND_DIST="$(mktemp -d)"
(cd frontend && VITE_USE_MOCK=false npm run build -- --outDir "$VIDEOQA_FRONTEND_DIST")
VIDEOQA_CONFIG="$PWD/configs/server91-real-dual.yaml" HOST=127.0.0.1 PORT=18096 bash scripts/run_gateway.sh
```

From a second terminal in `frontend/`, choose two distinct whole seconds at
least two seconds from both ends. Change the example below to match the file.

```sh
export VIDEOQA_VIDEO="$PWD/../docs/media/framewise/orbit.mp4"
export VIDEOQA_URL=http://127.0.0.1:18096
export VIDEOQA_QUESTION_A='这颗行星是什么颜色？周围有什么？'
export VIDEOQA_QUESTION_B='这颗行星表面有哪些颜色？'
VIDEOQA_A=10 VIDEOQA_B=28 VIDEOQA_REPORT="$(mktemp -d)" npm run test:real
```

Set `VIDEOQA_QUESTION_A` and `VIDEOQA_QUESTION_B` to customize the questions
without timestamps. The script supplies the time for each. Swap the timestamps
and questions to test reverse order. The check uses browser upload, six
streaming turns, player seeking, paired playback, historical replay and
per-turn UI versus SSE checks. The session is closed on exit. Uploaded
media follows normal gateway retention. The test prints the report directory.
Review the answers against the source frames separately. A passing run
does not establish factual accuracy.

The inspector labels worker-wide prefix counter deltas as estimates.
Avoid concurrent traffic from other gateways. A token-count mismatch hides
the estimated hit rate and makes this isolated acceptance check fail.
A reused video can already have a warm prefix on the first turn.
