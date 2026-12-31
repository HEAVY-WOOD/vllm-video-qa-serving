"""One foreground request per turn, including failure and retry paths."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from videoqa.api.app import create_app
from videoqa.video.sampling import VideoSampler
from videoqa.worker.client import VLLMWorkerClient

DONE = "data: [DONE]\n\n"


def delta(content, **fields):
    choice = {"delta": {"content": content}, **fields}
    return "data: " + json.dumps({"choices": [choice]}) + "\n\n"


class Reply(httpx.AsyncByteStream):
    def __init__(self, body):
        self.body = body
        self.closed = False

    async def __aiter__(self):
        if isinstance(self.body, bytes):
            # Exercise the actual HTTPX UTF-8 decoder, including split CRLF and [DONE].
            for byte in self.body:
                yield bytes([byte])
            return
        for line in self.body.splitlines(keepends=True):
            yield line.encode()
        if not self.body:
            raise httpx.ReadError("private worker diagnostics")

    async def aclose(self):
        self.closed = True


@pytest.fixture
def engine(tmp_path, monkeypatch, request):
    # The default adapter must run with only the published gateway dependencies.
    for name in ("videoqa.engine", "videoqa.worker.vision", "videoqa.worker.vision_queue", "vllm"):
        monkeypatch.setitem(sys.modules, name, None)
    config = tmp_path / "config.yaml"
    if hasattr(request, "param"):
        source = Path(__file__).parents[2] / "configs" / request.param
        settings = yaml.safe_load(source.read_text())
        settings["runtime"]["data_root"] = str(tmp_path / "data")
        config.write_text(yaml.safe_dump(settings))

        async def prepare(self, source, **kwargs):
            return source, None

        monkeypatch.setattr(VideoSampler, "prepare", prepare)
    else:
        config.write_text("""runtime:
  data_root: data
worker_mode: real
model:
  path: /mock-model
workers:
  - id: w
    host: worker
    port: 8101
    max_model_len: 8192
routing:
  prefill_admission: decode_aware
""")
    state = SimpleNamespace(calls=[], bodies=[], replies=[], snapshots=None)

    def handle(req):
        if req.url.path == "/metrics" and state.snapshots is not None:
            return state.snapshots.pop(0)
        if req.url.path in ("/health", "/metrics"):
            return httpx.Response(200, text="")
        body = json.loads(req.content)
        if req.url.path == "/tokenize":
            state.counted = body["messages"]
            return httpx.Response(200, json={"count": 100, "tokens": [151656] * 80 + [1] * 20})
        assert req.url.path == "/v1/chat/completions"
        assert body["messages"] == state.counted
        state.calls.append(body)
        response = state.bodies.pop(0)
        reply = Reply(response(req) if callable(response) else response)
        state.replies.append(reply)
        return httpx.Response(200, stream=reply)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="http://worker")

    def factory(spec):
        return VLLMWorkerClient(worker_id=spec.worker_id, endpoint=spec.endpoint(), client=http)

    app = create_app(config, worker_client_factory=factory)
    (app.state.video_storage.root / "vid_test.mp4").write_bytes(b"fixture")
    with TestClient(app) as client:
        sid = client.post("/v1/sessions", json={"video_id": "vid_test"}).json()["session_id"]
        state.session = app.state.sessions.get(sid)
        state.path = f"/v1/sessions/{sid}/turns"
        state.app = app
        state.client = client

        def released():
            assert not state.session.turn_lock.locked()
            for worker in app.state.workers.values():
                assert worker.active_requests == 0 and not worker.waiting_foreground
                assert worker._slots._value == worker.max_concurrency
                gate = app.state.admission[worker.worker_id]
                assert not (gate.waiting or gate.prefilling or gate.decoding)
            assert all(reply.closed for reply in state.replies)

        def ask(body, **kwargs):
            state.bodies.append(body)
            response = client.post(state.path, json={"question": "describe", **kwargs})
            response.raise_for_status()
            released()
            return [(event.splitlines()[0][7:], json.loads(event.splitlines()[1][6:]))
                    for event in response.text.strip().split("\n\n")]

        state.released = released
        state.ask = ask
        try:
            yield state
        finally:
            client.portal.call(http.aclose)


@pytest.mark.parametrize("body", [
    DONE,
    delta("", finish_reason="stop") + DONE,
    delta("", finish_reason="length") + DONE,
    delta(" \n") + delta("\t\u3000") + DONE,
    delta(None) + DONE,
    'data: {"choices":[],"usage":{"prompt_tokens":12}}\n\n' + DONE,
    delta("partial", finish_reason="stop"),
    delta("partial") + "data: {bad\n\n" + DONE,
    delta("partial") + 'data: {"error":{"message":"private"}}\n\n' + DONE,
    delta("partial") + 'event: error\ndata: {"message":"private"}\n\n' + DONE,
    delta("partial") + delta("discard", finish_reason="abort") + DONE,
    delta("partial") + delta(None, finish_reason="error") + DONE,
    delta({"invalid": "private"}) + DONE,
    delta("partial") + 'data: {"id":"chatcmpl-private","choices":[]}\n\n' + DONE,
    delta("partial") + 'data: {"choices":[],"usage":{"prompt_tokens":10}}\n\n',
    delta("partial") + 'data: {"choices":[{"delta":{},"finish_reason":"abort"}]}\n\n' + DONE,
    "",
], ids=["done-only", "empty-stop", "empty-length", "whitespace", "null", "usage-only",
        "eof", "json", "error-payload", "error-event", "abort", "error", "bad-content", "wrong-response",
        "usage-then-eof", "late-abort", "transport"])
def test_invalid_stream_preserves_history_and_allows_retry(engine, body):
    engine.ask(delta("keep") + DONE)
    session = engine.session
    before = list(session.history)
    events = engine.ask(body, question="failed")
    assert [kind for kind, _ in events if kind != "token"] == ["meta", "error"]
    assert events[-1][1]["code"] == "worker_error"
    assert "private" not in str(events) and "private" not in session.last_error
    assert session.history == before and session.error_count == 1
    assert session.status == "error"
    assert engine.ask(delta("ok") + DONE, question="retry")[-1][0] == "done"
    assert session.status == "active" and session.recovery_count == 1
    assert session.last_error is None and len(session.history) == 4
    assert session.history[-1].content == "ok" and len(engine.calls) == 3
    assert engine.calls[-1]["messages"][:-1] == [item.model_dump() for item in before]


def test_first_empty_answer_does_not_consume_video_prefix(engine):
    assert engine.ask(DONE)[-1][0] == "error"
    assert not engine.session.history
    assert engine.ask(delta("ok") + DONE)[-1][0] == "done"
    assert engine.calls[0]["messages"] == engine.calls[1]["messages"]
    assert engine.calls[1]["messages"][0]["content"][0]["type"] == "video_url"


@pytest.mark.parametrize("limit", [None, 1, 256, 1024, 2048, 4096])
def test_one_request_and_one_commit(engine, limit):
    kwargs = {} if limit is None else {"max_tokens": limit}
    reason = {} if limit is None else {"finish_reason": "length"}
    events = engine.ask(": heartbeat\n\n" + delta(None) + delta(" 答") +
                        delta([{"type": "text", "text": "案 "}], **reason) + DONE, **kwargs)
    assert [k for k, _ in events] == ["meta", "token", "token", "metrics", "done"]
    assert events[0][1]["turn_id"] == events[-1][1]["turn_id"]
    assert len(engine.session.history) == 2 and engine.session.history[-1].content == " 答案 "
    assert len(engine.calls) == 1
    body = engine.calls[0]
    assert set(body) == {"model", "messages", "max_tokens", "temperature", "stream", "stream_options"}
    assert body["temperature"] == 0.1 and body["max_tokens"] == (limit or 256)
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
    assert events[-2][1]["metrics"]["context"]["max_tokens"] == (limit or 256)


@pytest.mark.parametrize("limit", [0, 4097])
def test_invalid_budget_is_rejected_before_worker(engine, limit):
    response = engine.client.post(engine.path, json={"question": "q", "max_tokens": limit})
    assert response.status_code == 422 and not engine.calls and not engine.session.history
    engine.released()


@pytest.mark.parametrize("event", [
    "start", "meta", "token", "metrics", "done", "after-token", "after-metrics",
    "broken-token", "broken-done", "after-done",
])
@pytest.mark.parametrize("with_history", [False, True])
def test_cancel_during_downstream_send_releases_turn(engine, event, with_history):
    # A previous successful exchange must survive a failed follow-up.
    if with_history:
        engine.ask(delta("keep") + DONE, question="first")
    prior = list(engine.session.history)
    # A buffered HTTP test client would hide cancellation between two SSE events.
    async def interrupt():
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "method": "POST", "path": engine.path, "query_string": b"",
                 "headers": [(b"content-type", b"application/json")]}
        body = b'{"question":"cancel me"}'

        disconnected = False

        async def receive():
            nonlocal body
            if disconnected:
                return {"type": "http.disconnect"}
            if body:
                data, body = body, None
                return {"type": "http.request", "body": data}
            await asyncio.Event().wait()

        async def send(message):
            nonlocal disconnected
            if message.get("body", b"").startswith(b"event: done\n"):
                assert engine.session.turn_lock.locked()
                assert engine.session.history == prior
            if event.startswith("broken-"):
                name = event.removeprefix("broken-")
                if message.get("body", b"").startswith(f"event: {name}\n".encode()):
                    raise BrokenPipeError("downstream closed")
            if event == "after-done" and message.get("more_body") is False:
                raise asyncio.CancelledError
            if event.startswith("after-"):
                target = event.removeprefix("after-")
                if message.get("body", b"").startswith(f"event: {target}\n".encode()):
                    disconnected = True
            if event == "start" and message["type"] == "http.response.start":
                raise asyncio.CancelledError
            if message.get("body", b"").startswith(f"event: {event}\n".encode()):
                raise asyncio.CancelledError

        try:
            await engine.app(scope, receive, send)
        except (BrokenPipeError, ClientDisconnect):
            return event.startswith("broken-")
        except asyncio.CancelledError:
            return not event.startswith("broken-")
        return False

    if event not in ("start", "meta"):
        engine.bodies.append(delta("discard") + DONE)
    assert engine.client.portal.call(interrupt), "cancelled stream unexpectedly completed"
    engine.released()
    committed = event == "after-done"
    assert engine.session.cancelled_count == (0 if committed else 1)
    assert engine.session.status == "active" and engine.session.error_count == 0
    if committed:
        # The empty HTTP trailer failed after ASGI accepted the terminal event.
        assert len(engine.session.history) == len(prior) + 2
        assert engine.session.history[-1].content == "discard"
    else:
        assert engine.session.history == prior
    before_retry = [item.model_dump() for item in engine.session.history]
    result = engine.ask(delta("retry") + DONE)
    assert result[-1][0] == "done"
    assert result[-1][1]["turn_id"] == ("turn_0003" if with_history else "turn_0002")
    assert engine.calls[-1]["messages"][:-1] == before_retry
    assert len(engine.session.history) == len(before_retry) + 2


@pytest.mark.parametrize("engine, workers, slots, mode", [
    ("server91-real-single.yaml", 1, 1, "continuous"),
    ("server91-real-dual.yaml", 2, 1, "continuous"),
    ("server91-batching.yaml", 1, 4, "continuous"),
    ("server91-cache-aware.yaml", 1, 4, "cache_aware"),
    ("server91-decode-aware.yaml", 1, 4, "decode_aware"),
], indirect=["engine"])
def test_published_worker_profiles_without_experimental_modules(engine, workers, slots, mode):
    state = engine.app.state
    assert len(state.workers) == workers
    seen = set()
    for i in range(workers):
        if i:
            sid = engine.client.post("/v1/sessions", json={"video_id": "vid_test"}).json()["session_id"]
            engine.session = state.sessions.get(sid)
            engine.path = f"/v1/sessions/{sid}/turns"
        events = engine.ask(delta("ok") + DONE)
        assert events[-1][0] == "done"
        wid = events[0][1]["worker_id"]
        seen.add(wid)
        assert state.workers[wid].max_concurrency == slots
        assert state.admission[wid].mode == mode
        assert engine.calls[-1]["max_tokens"] == 256
        cache = events[-2][1]["metrics"]["cache"]
        attribution = "worker_counter_delta_single_concurrency" if slots == 1 else "unavailable"
        assert cache["attribution"] == attribution
    assert seen == set(state.workers)


def test_registry_checks_before_replacing_history_or_clearing_an_error(engine):
    registry = engine.app.state.sessions
    sid = engine.session.session_id
    registry.mark_success(sid, question="old", answer="keep")
    before = registry.history(sid)
    registry.mark_error(sid, "previous")
    with pytest.raises(ValueError, match="blank"):
        registry.mark_success(sid, question="new", answer=" \t", history_base=[])
    assert registry.history(sid) == before
    assert engine.session.status == "error" and engine.session.last_error == "previous"


def test_split_unicode_and_crlf_commit_once(engine):
    body = ': ping\r\n\r\ndata: {"choices":[{"delta":{"content":"画面 🌏"}}]}\r\n\r\n'
    events = engine.ask((body + 'data: [DONE]\r\n\r\n').encode())
    assert [kind for kind, _ in events] == ["meta", "token", "metrics", "done"]
    assert events[1][1]["text"] == engine.session.history[-1].content == "画面 🌏"


@pytest.mark.parametrize("engine, hit", [
    ("server91-batching.yaml", 0),
    ("server91-batching.yaml", 64),
    ("server91-batching.yaml", None),
    ("server91-real-single.yaml", 0),
    ("server91-real-single.yaml", 64),
], indirect=["engine"])
def test_request_usage_is_bound_to_the_current_response(engine, hit):
    # Single-slot native usage wins even if the first scrape failed.
    # Multi-slot workers must never read the shared counters.
    single = next(iter(engine.app.state.workers.values())).max_concurrency == 1
    engine.snapshots = [
        httpx.Response(503),
        httpx.Response(200, text="vllm:prefix_cache_queries_total 10000\n"
                                "vllm:prefix_cache_hits_total 6000\n"),
    ] if single else []

    def reply(request):
        request_id = request.headers["X-Request-Id"]
        usage = {"prompt_tokens": 100, "completion_tokens": 1}
        if hit is not None:
            usage["prompt_tokens_details"] = {"cached_tokens": hit}
        payload = {"id": "chatcmpl-" + request_id, "choices": [], "usage": usage}
        return delta("ok") + "data: " + json.dumps(payload) + "\n\n" + DONE

    events = engine.ask(reply)
    assert [kind for kind, _ in events] == ["meta", "token", "metrics", "done"]
    request_id = events[0][1]["request_id"]
    m = events[-2][1]["metrics"]
    assert request_id == m["request_id"]
    assert m["worker_response_id"] == "chatcmpl-" + request_id
    assert m["usage"]["prompt_tokens"] == 100 and m["usage"]["completion_tokens"] == 1
    assert engine.snapshots == []
    cache = m["cache"]
    assert cache["attribution"] == ("unavailable" if hit is None else "vllm_request_usage")
    assert cache["prefix_hit_tokens"] == hit
    assert cache["prefix_hit_ratio"] == (None if hit is None else hit / 100)


def test_queued_turn_sees_only_committed_history_after_eof(engine):
    engine.ask(delta("keep") + DONE, question="first")
    prior = [m.model_dump() for m in engine.session.history]
    engine.bodies.extend([delta("discarded"), delta("next answer") + DONE])

    async def run():
        waiting = asyncio.Event()

        async def next_turn():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=engine.app), base_url="http://gateway"
            ) as client:
                waiting.set()
                return await client.post(engine.path, json={"question": "next"})

        async def receive():
            nonlocal body
            if body:
                data, body = body, None
                return {"type": "http.request", "body": data}
            await asyncio.Event().wait()

        async def send(message):
            nonlocal queued
            data = message.get("body", b"")
            if data.startswith(b"event: token\n"):
                queued = asyncio.create_task(next_turn())
                await asyncio.wait_for(waiting.wait(), timeout=3)
                assert engine.session.turn_lock.locked() and not queued.done()
                assert engine.session.turn_count == 2
            if data:
                received.append(data)

        body = b'{"question":"failed"}'
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "method": "POST", "path": engine.path, "query_string": b"",
                 "headers": [(b"content-type", b"application/json")]}
        queued, received = None, []
        await engine.app(scope, receive, send)
        assert received[-1].startswith(b"event: error\n")
        result = await asyncio.wait_for(queued, timeout=3)
        assert result.status_code == 200 and result.text.count("event: done") == 1

    engine.client.portal.call(run)
    engine.released()
    assert engine.calls[-1]["messages"][:-1] == prior
    assert engine.session.error_count == engine.session.recovery_count == 1
    assert engine.session.history[-1].content == "next answer"
    assert len(engine.session.history) == 4
