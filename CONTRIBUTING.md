# Contributing

## Local checks

Install the project with test dependencies and run the same checks used by CI:

```bash
python -m pip install -e ".[test]"
python -m compileall -q src scripts tests benchmarks
python -m unittest discover -s tests/regression -p 'test_*.py' -v
python -m pytest -q tests
(cd frontend && npm ci && npm test && VITE_USE_MOCK=false npm run build && npm run test:interaction)
```

Use Python 3.10–3.12 and Node 22. The browser checks need Chrome with H.264 support and FFmpeg with libx264. Set CHROME_BIN if Chrome is outside /usr/bin/google-chrome. The tests use local fixtures and intercepted requests. They require no model weights or GPU.

The release checklist lives in [docs/release_checklist.md](docs/release_checklist.md). Keep the current version in sync across Python, OpenAPI, the frontend and the lockfile. The tag workflow reads the exact version heading in CHANGELOG.md.

## Pull requests

Keep changes focused on one serving concern. Add a regression test for routing, protocol, health, or metrics behavior. Document any change to the request schema, worker configuration, or APC attribution semantics.
