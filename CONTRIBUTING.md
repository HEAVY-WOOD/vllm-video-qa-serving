# Contributing

## Local checks

Install the project with test dependencies and run the same checks used by CI:

```bash
python -m pip install -e ".[test]"
python -m compileall -q src scripts tests
./scripts/run_regression.sh
```

The regression suite uses mock transports and does not load a model. Real vLLM workers are reserved for the 91-server acceptance run.

## Pull requests

Keep changes focused on one serving concern. Add a regression test for routing, protocol, health, or metrics behavior. Document any change to the request schema, worker configuration, or APC attribution semantics.
