# Video QA Console

With Node 22.13+ installed, run these commands in this directory.

```sh
npm ci
npm test
npm run build
npm run dev
```

The default demo uses browser-local mock responses. Use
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
