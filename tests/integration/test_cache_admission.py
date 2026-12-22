import asyncio
import json

import httpx
import pytest

from videoqa.api.app import create_app
from videoqa.context_budget import ContextBudgetManager
from videoqa.gateway.admission import PrefillAdmission
from videoqa.gateway.prefix import PrefixLedger, fingerprint
from videoqa.worker.client import VLLMWorkerClient
from videoqa.worker.protocol import PromptCount, WorkerMessage


def test_multimodal_identity_and_immutable_files(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"a")
    b.write_bytes(b"b")

    def key(path, model="a", ids=None):
        media = {"type": "video_url", "video_url": {"url": path.as_uri()}}
        return fingerprint(model, [{"content": [media]}],
                           ids or [1]*17 + [151656]*40 + [9]*7)

    old = key(a)
    assert len(old) == 4 and old == key(a)
    assert old[0] == key(b)[0] and old[1:] != key(b)[1:]
    assert old[0] != key(a, "b")[0]
    assert key(a, ids=[1]*64) == ()
    a.write_bytes(b"updated")
    assert key(a) != old
    a.unlink()
    assert not key(a)


def test_accounting_invalidation_and_worker_isolation(monkeypatch):
    clock = [10.]
    monkeypatch.setattr("videoqa.gateway.prefix.time", type(
        "Clock", (), {"monotonic": lambda: clock[0]}))
    blocks = (b"x",)*10
    l = PrefixLedger(320, 2)

    def estimate(key="s"):
        return l.estimate(key, blocks, 160)

    a = estimate()
    l.reserve(a, 1)
    assert not estimate().hit
    l.complete(a, 160, 0)
    assert estimate().hit == 144 and not estimate("other").hit
    assert not PrefixLedger(320).estimate("s", blocks, 160).hit
    assert l.estimate("s", blocks[:3]+(b"y",)*7, 160).hit == 48
    clock[0] += 3
    assert estimate().source == "expired"
    clock[0] -= 3
    l.reserve(estimate("other"), 1)
    assert estimate().source == "pressure"
    l.reset()
    l.complete(a, 160, 0)
    assert not estimate().hit
    l.complete(estimate(), 160, 0)
    previous = estimate()
    l.complete(previous, 160, 16)
    assert not estimate().hit
    l.complete(previous, 160, 144)
    assert not estimate().hit
    l.complete(estimate(), 160, None)
    assert not l.entries
    for i in range(140):
        l.complete(estimate(str(i)), 160, 0)
    assert len(l.entries) == 128


@pytest.mark.parametrize("kwargs", [dict(fast_tokens=True), dict(fast_tokens=2048),
                                     dict(cache_capacity=-1), dict(cache_ttl=0)])
def test_invalid_config(kwargs):
    with pytest.raises(ValueError):
        PrefillAdmission("cache_aware", **kwargs)


def test_one_predicted_prefill_and_reset_while_waiting():
    async def check():
        g = PrefillAdmission("cache_aware", max_wait_ms=100)
        blocks = (b"x",)*400
        for s in ["x", "y"]:
            t = g.ledger.estimate(s, blocks, 6400)
            g.ledger.complete(t, 6400, 0)
        await g.admit("orig", 6900, True)

        def launch(s):
            return asyncio.create_task(g.admit(s, 6401, True, session=s, blocks=blocks))

        x = launch("x")
        await asyncio.sleep(0)
        assert not x.done()
        g.first_text("orig")
        d = await x
        assert d.fast and d.reason == "cached_decode" and d.ticket.remaining == 1
        y = launch("y")
        await asyncio.sleep(0)
        assert not y.done()
        g.ledger.reset()
        g.first_text("x")
        d = await y
        assert not d.fast and not d.ticket.hit and d.reason == "deadline"
        for r in ("orig", "x", "y"):
            g.finish(r)
        assert not (g.decoding or g.prefilling or g.waiting)
    asyncio.run(check())


def test_trim_retains_selected_probe():
    async def check():
        seen = []
        history = [WorkerMessage(role=r, content="x") for r in ("user", "assistant")*6]

        async def probe(h):
            seen.append(len(h))
            return PromptCount(count=32*len(h)+16, prefix_blocks=(bytes([len(h)]),))

        result = await ContextBudgetManager(max_model_len=170, safety_margin_tokens=0).prepare(
            history=history, question="x", include_video=False, max_tokens=10, count_prompt=probe)
        assert len(result.history) == 4
        assert result.prefix_blocks == (bytes([4]),)
    asyncio.run(check())


def test_real_adapter_cache_feedback_and_delete(tmp_path):
    async def check():
        config = tmp_path / "config.yaml"
        config.write_text(f"""runtime:
  data_root: {tmp_path}
worker_mode: real
model:
  path: /model
  name: qwen2.5-vl-7b-instruct
workers:
  - id: w
    host: worker
    port: 1234
    enable_prefix_caching: true
    max_num_seqs: 2
    per_request_metrics: true
routing:
  prefill_admission: cache_aware
  max_concurrent_requests_per_worker: 4
""")
        hits = iter((0, 3984, 0, 0))

        async def handler(req):
            if req.url.path == "/health":
                return httpx.Response(200, json={})
            if req.url.path == "/tokenize":
                return httpx.Response(200, json={"count": 4000, "tokens": [151656]*4000})
            data = dict(id="chatcmpl-" + req.headers["X-Request-Id"],
                        choices=[dict(delta=dict(content="ok"))],
                        usage=dict(prompt_tokens=4000, completion_tokens=3,
                                   prompt_tokens_details={"cached_tokens": next(hits)}))
            return httpx.Response(200, text="data: "+json.dumps(data)+"\n\ndata: [DONE]\n")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="http://worker") as http:
            def factory(spec):
                return VLLMWorkerClient(worker_id="w", endpoint="http://worker", client=http)

            app = create_app(config, worker_client_factory=factory)
            g = app.state.admission["w"]
            (app.state.video_storage.root / "vid_test.mp4").write_bytes(b"video")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://app") as c:
                sid = (await c.post("/v1/sessions", json={"video_id": "vid_test"})).json()["session_id"]

                async def ask():
                    r = await c.post(f"/v1/sessions/{sid}/turns", json={"question": "ok"})
                    assert "event: done" in r.text
                    events = [json.loads(x[6:]) for x in r.text.splitlines() if x.startswith("data: ")]
                    return next(d["metrics"]["cache"] for d in events if d.get("metrics"))

                assert (await ask())["prediction_source"] == "cold"
                await g.admit("orig", 5000, False)
                g.first_text("orig")
                second = await ask()
                assert second["fast_path"] and second["predicted_prefill_tokens"] == 16
                assert second["prediction_error_tokens"] == 0
                g.finish("orig")
                assert (await ask())["prediction_error_tokens"] == -3984
                assert (await ask())["prediction_source"] == "cold"
                assert sid in g.ledger.entries
                assert "videoqa_prefill_absolute_error_tokens_count" in (await c.get("/metrics")).text
                await c.delete("/v1/sessions/"+sid)
                assert sid not in g.ledger.entries
    asyncio.run(check())


def test_refund_only_newest_reservation():
    ledger = PrefixLedger(28672)
    blocks = (b"x",)*437
    for session in "abcd":
        t = ledger.estimate(session, blocks, 7000)
        ledger.reserve(t, 256)
        ledger.complete(t, 7000, 0, 4)
    assert ledger.cursor == 4 * 7008
    a = ledger.estimate("a", blocks, 7000)
    assert a.hit == 6992
    ledger.reserve(a, 128)
    b = ledger.estimate("b", blocks, 7000)
    ledger.reserve(b, 128)
    cursor = ledger.cursor
    ledger.complete(a, 7000, 6992, 1)
    assert ledger.cursor == cursor
    ledger.complete(b, 7000, 6992, 1)
    assert ledger.cursor == b.mark + 16
    assert ledger.entries["b"].mark == b.mark - 6992
