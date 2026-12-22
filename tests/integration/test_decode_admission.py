import asyncio
import json
from pathlib import Path

import httpx
import pytest

from videoqa.api.app import create_app
from videoqa.gateway.admission import PrefillAdmission
from videoqa.worker.client import VLLMWorkerClient


@pytest.mark.parametrize("args", [("wrong",), ("decode_aware", False),
                                   ("continuous", 0), ("decode_aware", 1, -1),
                                   ("continuous", 2, 1.5)])
def test_invalid_policy(args):
    with pytest.raises(ValueError):
        PrefillAdmission(*args)


def test_continuous_passthrough_and_worker_isolation():
    async def check():
        g = PrefillAdmission()
        assert (await g.admit("x", 6000, True)).reason == "continuous"
        g.first_text("x")
        assert not g.decoding
        a, b = PrefillAdmission("decode_aware"), PrefillAdmission("decode_aware")
        await a.admit("a", 4000, True)
        assert (await b.admit("b", 5000, False)).reason == "clear"
        with pytest.raises(ValueError):
            await a.admit("a", 10, False)
    asyncio.run(check())


def test_protect_followup_before_first_text_then_batch_waiters():
    async def check():
        g = PrefillAdmission("decode_aware")
        await g.admit("existing", 7000, True)
        jobs = [asyncio.create_task(g.admit(str(i), 2048, False)) for i in range(3)]
        await asyncio.sleep(0)
        assert len(g.waiting) == 3
        g.first_text("existing")
        assert not g.prefilling and g.decoding == {"existing"}
        assert (await g.admit("tiny", 50, False)).reason == "short"
        g.finish("tiny")
        await asyncio.sleep(0)
        assert all(not t.done() for t in jobs)
        g.finish("existing")
        for d in await asyncio.wait_for(asyncio.gather(*jobs), 1):
            assert d.reason == "after_prefill" and d.wait_ms > 0
        assert len(g.prefilling) == 3 and not g.waiting
    asyncio.run(check())


def test_bounded_wait_cancellation_and_idempotent_cleanup():
    async def check():
        g = PrefillAdmission("decode_aware", 100, 30)
        await g.admit("first", 300, False)
        g.first_text("first")
        job = asyncio.create_task(g.admit("cancel", 400, False))
        await asyncio.sleep(0)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        d = await asyncio.wait_for(g.admit("late", 500, False), 1)
        assert d.reason == "deadline" and 25 <= d.wait_ms < 1000
        g.finish("late")
        g.finish("first")
        g.finish("first")
        assert not (g.waiting or g.prefilling or g.decoding)
    asyncio.run(check())


def test_real_path_cleanup_and_queue_accounting(tmp_path):
    async def check():
        config = tmp_path / "config.yaml"
        config.write_text(f"""runtime:
  data_root: {tmp_path}
worker_mode: real
model:
  path: /model
workers:
  - id: w
    host: worker
    port: 1234
    max_num_seqs: 2
    per_request_metrics: true
routing:
  prefill_admission: decode_aware
  max_concurrent_requests_per_worker: 4
""")
        async def handler(req):
            if req.url.path == "/health":
                return httpx.Response(200, json={})
            if req.url.path == "/tokenize":
                return httpx.Response(200, json={"count": 4000})
            if "broken" in req.content.decode():
                return httpx.Response(500)
            data = dict(id="chatcmpl-" + req.headers["X-Request-Id"],
                        choices=[dict(delta=dict(content="answer"))],
                        usage=dict(prompt_tokens=4000, completion_tokens=3),
                        metrics=dict(queue_time_ms=1, generation_time_ms=30))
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
                path = f"/v1/sessions/{sid}/turns"
                await g.admit("live", 3000, False)
                g.first_text("live")

                async def pending():
                    job = asyncio.create_task(c.post(path, json={"question": "question"}))
                    for _ in range(100):
                        await asyncio.sleep(.002)
                        if g.waiting:
                            return job
                    raise AssertionError("did not wait")
                job = await pending()
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
                assert not g.waiting and not app.state.sessions.get(sid).turn_lock.locked()
                job = await pending()
                g.finish("live")
                res = await asyncio.wait_for(job, 1)
                assert "event: done" in res.text
                data = [json.loads(s[6:]) for s in res.text.splitlines() if s.startswith("data: ")]
                t = next(d["metrics"]["timing"] for d in data if d.get("metrics"))
                assert t["admission_reason"] == "after_decode" and t["admission_wait_ms"] > 0
                assert t["tpot_ms"] == 15
                assert t["foreground_queue_ms"] == pytest.approx(sum(t[k] for k in (
                    "queue_ms", "session_queue_ms", "admission_wait_ms", "engine_queue_ms")))
                assert "event: error" in (await c.post(path, json={"question": "broken"})).text
                assert not (g.decoding or g.waiting or g.prefilling)
                assert not app.state.workers["w"].active_requests
    asyncio.run(check())


def test_optional_protection_for_initial_long_prefills():
    async def check():
        with pytest.raises(ValueError):
            PrefillAdmission("decode_aware", protect_initial=1)
        g = PrefillAdmission("decode_aware", protect_initial=True)
        await g.admit("new", 6000, False)
        task = asyncio.create_task(g.admit("other", 5000, False))
        await asyncio.sleep(0)
        assert "other" in g.waiting
        g.first_text("new")
        assert (await g.admit("tiny", 20, False)).reason == "short"
        g.finish("tiny")
        assert not task.done()
        g.finish("new")
        assert (await task).reason == "after_prefill"
        g.finish("other")
        assert not (g.prefilling or g.decoding or g.waiting)
    asyncio.run(check())


def test_example_config():
    from videoqa.config import load_config
    c = load_config(Path(__file__).parents[2] / "configs/server91-decode-aware.yaml")
    assert c["routing"]["prefill_admission"] == "decode_aware"
    assert c["workers"][0]["per_request_metrics"]
