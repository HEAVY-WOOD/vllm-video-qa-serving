import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from videoqa.api.app import create_app
from videoqa.worker.client import VLLMWorkerClient, _parse_usage
from videoqa.worker.launcher import WorkerLaunchConfig
from videoqa.worker.runtime import RealVLLMWorker

SPEC = WorkerLaunchConfig("gpu", "1", "worker", 8102, "/model", "qwen", "python",
                          "/videos", max_model_len=8192, max_num_seqs=4)


def test_launch_overrides():
    assert "--enable-per-request-metrics" not in SPEC.command()
    spec = replace(SPEC, per_request_metrics=True, enable_chunked_prefill=True,
                   max_num_batched_tokens=2048)
    command = spec.command()
    for key, expected in [("max-num-seqs", "4"), ("max-num-batched-tokens", "2048")]:
        assert command[command.index("--" + key) + 1] == expected
    assert {"--enable-per-request-metrics", "--enable-prompt-tokens-details",
            "--enable-chunked-prefill"}.issubset(command)
    assert "--no-enable-chunked-prefill" in replace(
        spec, enable_chunked_prefill=False, max_num_batched_tokens=8192).command()


@pytest.mark.parametrize("kwargs", [
    {"enable_chunked_prefill": "false"}, {"max_num_batched_tokens": 3},
    {"enable_chunked_prefill": False, "max_num_batched_tokens": 2048},
    {"per_request_metrics": "yes"}, {"max_num_seqs": 0}, {"max_num_seqs": True},
])
def test_invalid_flags(kwargs):
    with pytest.raises(ValueError):
        replace(SPEC, **kwargs)


@pytest.mark.parametrize("cached", [None, True, -1, 81, "32", 1.5])
def test_no_guessed_hits(cached):
    data = dict(id="chatcmpl-a", usage=dict(prompt_tokens=80,
                prompt_tokens_details=dict(cached_tokens=cached)),
                metrics=dict(queue_time_ms=-1, generation_time_ms=float("nan")))
    usage = _parse_usage(data, "a")
    assert usage.cached_tokens is usage.engine_queue_ms is usage.engine_decode_ms is None


def test_wrong_id_is_rejected():
    with pytest.raises(RuntimeError, match="completion ID"):
        _parse_usage({"id": "chatcmpl-unrelated"}, "original")


def test_overlapping_sse_and_no_global_snapshots():
    async def run():
        both = asyncio.Event()
        ids = []

        async def handler(req):
            assert req.url.path == "/v1/chat/completions"
            rid = req.headers["X-Request-Id"]
            ids.append(rid)
            i = len(ids)
            if i == 1:
                await asyncio.wait_for(both.wait(), 1)
            else:
                both.set()
            result = dict(id="chatcmpl-" + rid, choices=[],
                          usage=dict(prompt_tokens=100, completion_tokens=2,
                                     prompt_tokens_details=dict(cached_tokens=(i-1)*64)),
                          metrics=dict(queue_time_ms=i, time_to_first_token_ms=i*3,
                                       generation_time_ms=i*5))
            return httpx.Response(200, text='data: '+json.dumps(result)+'\n\ndata: [DONE]\n')

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="http://worker") as http:
            client = VLLMWorkerClient(worker_id="gpu", endpoint="http://worker", client=http)
            worker = RealVLLMWorker(SPEC, client=client, max_concurrency=4)

            async def ask(sid):
                gen = await worker.stream_generate(session_id=sid, turn_id="t", question="q",
                                                   turn_number=1, video_path="/x")
                async for _ in gen.tokens():
                    pass
                return gen.metrics

            results = await asyncio.gather(ask("a"), ask("b"))
            assert ids == ["a:t", "b:t"]
            for i, m in enumerate(results, 1):
                assert m.worker_response_id == "chatcmpl-" + m.request_id
                assert m.cache.attribution == "vllm_request_usage"
                assert m.cache.prefix_hit_tokens == (i-1)*64
                assert m.cache.mm_cache_hit_ratio is None
                assert m.timing.engine_queue_ms == i
                assert m.timing.prefill_ms == i*3
                assert m.timing.decode_ms == i*5
    asyncio.run(run())


def test_multi_slot_foreground_priority_and_cancellation():
    async def run():
        worker = RealVLLMWorker(SPEC, max_concurrency=2, client=object())
        worker.ready = True
        await worker.acquire(background=True)
        assert not worker.idle_for_prefill()
        # The other slot is immediately available to real traffic.
        await asyncio.wait_for(worker.acquire(), 1)
        assert worker.active_requests == 2
        waiting = asyncio.create_task(worker.acquire())
        await asyncio.sleep(0)
        assert worker.waiting_foreground == 1
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert worker.foreground_epoch == 2 and not worker.waiting_foreground
        worker.release()
        assert not worker.idle_for_prefill()
        worker.release()
        assert worker.idle_for_prefill()
    asyncio.run(run())


def test_sessions_serialize_only_their_own_turns(tmp_path):
    async def run():
        path = tmp_path/"server.yaml"
        path.write_text(f"""runtime:
  data_root: {tmp_path}
worker_mode: real
model:
  path: /model
workers:
  - id: w
    host: worker
    port: 1234
    max_num_seqs: 4
    per_request_metrics: true
routing:
  max_concurrent_requests_per_worker: 4
""")
        first, resume = asyncio.Event(), asyncio.Event()
        sent = []

        async def handler(req):
            if req.url.path == "/health":
                return httpx.Response(200, json={"status": "ok"})
            messages = json.loads(req.content)["messages"]
            if req.url.path == "/tokenize":
                return httpx.Response(200, json={"count": 10})
            sent.append(messages)
            if len(sent) == 1:
                first.set()
                await asyncio.wait_for(resume.wait(), 3)
            data = {"id": "chatcmpl-" + req.headers["X-Request-Id"],
                    "choices": [{"delta": {"content": "answer"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 1}}
            return httpx.Response(200, text="data: "+json.dumps(data)+"\n\ndata: [DONE]\n")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="http://worker") as http:
            def factory(spec):
                return VLLMWorkerClient(worker_id="w", endpoint="http://worker", client=http)

            app = create_app(path, worker_client_factory=factory)
            (app.state.video_storage.root/"vid_test.mp4").write_bytes(b"video")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://app") as c:
                async def new():
                    return (await c.post("/v1/sessions", json={"video_id": "vid_test"})).json()["session_id"]

                async def ask(sid, text):
                    response = await c.post("/v1/sessions/"+sid+"/turns", json={"question": text})
                    assert "event: done" in response.text
                    assert '"attribution": "unavailable"' in response.text

                a, b = await new(), await new()
                start = asyncio.create_task(ask(a, "first"))
                await asyncio.wait_for(first.wait(), 1)
                follow = asyncio.create_task(ask(a, "second"))
                await asyncio.wait_for(ask(b, "independent"), 1)
                assert not follow.done() and len(sent) == 2
                assert app.state.sessions.get(a).turn_count == 1
                cancelled = asyncio.create_task(ask(a, "cancelled"))
                await asyncio.sleep(0)
                cancelled.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await cancelled
                assert app.state.sessions.get(a).turn_lock.locked()
                resume.set()
                await asyncio.gather(start, follow)
                assert len(sent[-1]) == 3 and sent[-1][1]["content"] == "answer"
                assert not app.state.sessions.get(a).turn_lock.locked()
                assert app.state.workers["w"].idle_for_prefill()
                gate = app.state.sessions.get(a).turn_lock
                async with gate:
                    removing = asyncio.create_task(c.delete("/v1/sessions/"+a))
                    await asyncio.sleep(0)
                    assert not removing.done()
                    assert app.state.sessions.get(a).turn_count == 2
                assert (await removing).status_code == 200
                assert (await c.get("/v1/sessions/"+a)).status_code == 404
    asyncio.run(run())


def test_missing_id_has_no_request_level_cache_or_timing():
    usage = _parse_usage({"usage": {"prompt_tokens": 80,
                          "prompt_tokens_details": {"cached_tokens": 48}},
                          "metrics": {"queue_time_ms": 0.4}}, "unknown")
    assert usage.prompt_tokens == 80
    assert usage.cached_tokens is usage.engine_queue_ms is usage.response_id is None


def test_batched_example_uses_native_metrics():
    from pathlib import Path
    from videoqa.config import load_config

    config = load_config(Path(__file__).parents[2]/"configs/server91-batching.yaml")
    worker = WorkerLaunchConfig.from_server_config(config, config["workers"][0])
    assert worker.per_request_metrics and worker.enable_chunked_prefill
    assert config["routing"]["max_concurrent_requests_per_worker"] == 4
    assert config["context"]["comparison_prefix"] == "preemptible"
    assert worker.max_num_seqs in (2, 4)
