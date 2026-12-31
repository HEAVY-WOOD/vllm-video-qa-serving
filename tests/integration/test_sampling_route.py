import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from videoqa.api.app import create_app
from videoqa.video.probe import VideoMetadata
from videoqa.video.sampling import VideoSampler
from videoqa.worker.client import VLLMWorkerClient


def test_refit_then_keep_exact_multimodal_prefix(tmp_path, monkeypatch):
    config = tmp_path / "server.yaml"
    config.write_text(f"""runtime:
  data_root: {tmp_path}
worker_mode: real
model:
  path: /test
workers:
  - id: worker-0
    host: worker
    port: 8101
context:
  visual_token_budget: 6912
""")
    calls = []
    sent = []

    async def prepare(self, source, metadata=None, *, budget=None):
        assert source.parent == tmp_path / "videos"
        path = self.path_for(source, budget)
        path.parent.mkdir(exist_ok=True)
        path.touch()
        return path, None

    monkeypatch.setattr(VideoSampler, "prepare", prepare)
    monkeypatch.setattr("videoqa.video.storage.probe_video",
                        lambda p: VideoMetadata(600000, 1920, 1080, 30, "h264"))
    missing = False

    async def handle(req):
        if req.url.path in ["/health", "/metrics"]:
            return httpx.Response(200, text="ok")
        messages = json.loads(req.content)["messages"]
        url = messages[0]["content"][0]["video_url"]["url"]
        if req.url.path == "/tokenize":
            calls.append(url)
            n = 6912 if url.endswith("-6912.mp4") else 3840
            tokens = [151656] * n + [1] * 70
            return httpx.Response(200, json={"count": len(tokens), "max_model_len": 8192,
                                             "tokens": [] if missing else tokens})
        assert url == calls[-1]
        sent.append(messages)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                              'data: {"choices":[],"usage":{"prompt_tokens":3910}}\n\ndata: [DONE]\n\n')

    def factory(spec):
        return VLLMWorkerClient(worker_id=spec.worker_id, endpoint=spec.endpoint(),
                                client=httpx.AsyncClient(transport=httpx.MockTransport(handle),
                                                         base_url=spec.endpoint()))

    app = create_app(config, worker_client_factory=factory)
    with TestClient(app) as client:
        upload = client.post("/v1/videos", files={"file": ("test.mp4", b"test")}).json()
        session = client.post("/v1/sessions", json={"video_id": upload["video_id"]}).json()
        sid = session["session_id"]
        path = f"/v1/sessions/{sid}/turns"
        res = client.post(path, json={"question": "first", "max_tokens": 4096})
        assert res.status_code == 200
        metrics = json.loads(res.text.split("event: metrics\ndata: ")[1].splitlines()[0])["metrics"]
        assert metrics["usage"]["video_tokens"] == 3840
        assert 0 <= metrics["timing"]["ttft_ms"] <= metrics["timing"]["total_ms"]
        assert calls[0].endswith("-6912.mp4") and calls[1].endswith("-3840.mp4")
        assert Path(upload["path"]).read_bytes() == b"test"
        assert client.post(path, json={"question": "second"}).status_code == 200
        assert len(calls) == 3 and calls[-1] == calls[1]
        assert sent[0][0] == sent[1][0] and len(sent[1]) == 3
        before = app.state.sessions.history(sid)
        missing = True
        assert client.post(path, json={"question": "third"}).status_code == 502
        assert app.state.sessions.history(sid) == before
        assert app.state.workers["worker-0"].active_requests == 0


@pytest.mark.parametrize("memory, failover", [(False, False), (True, False), (True, True)])
def test_query_clip_lifetime_and_replay(tmp_path, monkeypatch, memory, failover):
    config = tmp_path / "server.yaml"
    backup = """  - id: worker-1
    host: backup
    port: 8102
routing:
  spillover_on_unhealthy_worker: true
""" if failover else ""
    config.write_text(f"""runtime:
  data_root: {tmp_path}
worker_mode: real
model:
  path: /test
workers:
  - id: worker-0
    host: worker
    port: 8101
{backup}context:
  visual_token_budget: 6912
  local_video_token_budget: 2304
  local_video_memory: {memory}
""")
    sent, counted, clips = [], [], []
    offline = False
    source_meta = VideoMetadata(600000, 1920, 1080, 24, "h264")
    samples = {}

    async def encode(self, source, target, duration, plan, *, start_ms=None):
        if source not in clips:
            assert source.read_bytes() == b"original"
        target.touch()
        samples[target] = VideoMetadata(duration, plan.width, plan.height, 2, "h264", plan.frames)
        if start_ms is not None or source in clips:
            clips.append(target)

    def probe(path):
        return samples.get(path, source_meta)

    monkeypatch.setattr(VideoSampler, "encode", encode)
    for module in ["storage", "sampling", "focus", "memory"]:
        monkeypatch.setattr(f"videoqa.video.{module}.probe_video", probe)

    def urls(messages):
        return [item["video_url"]["url"] for m in messages if isinstance(m["content"], list)
                for item in m["content"] if item["type"] == "video_url"]

    async def handle(req):
        if offline and req.url.host == "worker":
            return httpx.Response(503)
        if req.url.path in ["/health", "/metrics"]:
            return httpx.Response(200, text="ok")
        messages = json.loads(req.content)["messages"]
        media = urls(messages)
        assert media[0].endswith("-4608.mp4")
        assert all(Path(url.removeprefix("file://")).is_file() for url in media)
        tokens = [151656] * 4608 + [3] * 70
        if len(media) == 3:
            tokens += [151656] * 1152 + [2] + [151656] * 1152
        elif len(media) > 1:
            assert media[1] in [p.as_uri() for p in clips]
            n = 2305 if "overflow" in str(messages) else 2304
            tokens += [151656] * n
        if req.url.path == "/tokenize":
            counted.append(messages)
            return httpx.Response(200, json={"count": len(tokens), "tokens": tokens})
        assert messages == counted[-1]
        sent.append(messages)
        if "broken-answer" in str(messages):
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        if "empty-answer" in str(messages):
            return httpx.Response(200, text="data: [DONE]\n\n")
        usage = json.dumps({"choices": [], "usage": {"prompt_tokens": len(tokens)}})
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                              f'data: {usage}\n\ndata: [DONE]\n\n')

    def factory(spec):
        return VLLMWorkerClient(worker_id=spec.worker_id, endpoint=spec.endpoint(),
                                client=httpx.AsyncClient(transport=httpx.MockTransport(handle),
                                                         base_url=spec.endpoint()))

    app = create_app(config, worker_client_factory=factory)
    with TestClient(app) as client:
        upload = client.post("/v1/videos", files={"file": ("test.mp4", b"original")}).json()
        session = client.post("/v1/sessions", json={"video_id": upload["video_id"]}).json()
        sid = session["session_id"]
        path = f"/v1/sessions/{sid}/turns"
        for i, q in enumerate(["00:03", "09:30到09:34", "总结一下"]):
            res = client.post(path, json={"question": q})
            assert res.status_code == 200
            m = json.loads(res.text.split("event: metrics\ndata: ")[1].splitlines()[0])["metrics"]
            assert m["usage"]["global_video_tokens"] == 4608
            assert m["usage"]["local_video_tokens"] == (2304 if i < 2 else 0)
            assert bool(m["focus"]) == (i < 2)
            assert len(urls(sent[-1])) == (2 if i < 2 else 1)
            assert urls(sent[-1])[0] == urls(sent[0])[0]
            assert len(sent[-1]) == 2 * i + 1
            assert "focus.mp4" not in str(app.state.sessions.history(sid))
            assert all(p.exists() == memory for p in clips)
        before = app.state.sessions.history(sid)
        assert client.post(path, json={"question": "10:01"}).status_code == 422
        assert client.post(path, json={"question": "00:04 overflow"}).status_code == 413
        assert len(clips) == 3 and not clips[-1].exists()
        assert len(sent) == 3 and app.state.sessions.history(sid) == before
        if memory:
            assert len(app.state.clip_cache.items) == 2
            assert app.state.sessions.get(sid).focus_windows == [(1000, 5000), (570000, 574000)]

            def ask(q, mode="auto"):
                response = client.post(path, json={"question": q, "focus_mode": mode})
                assert response.status_code == 200
                payload = response.text.split("event: metrics\ndata: ")[1].splitlines()[0]
                return json.loads(payload)["metrics"]

            assert ask("不带时间")["focus_source"] == "global"
            assert ask("再看看", "last")["focus"]["cache_status"] == "hit"
            assert ask("还有什么？")["focus_source"] == "followup"
            assert len(clips) == 3
            assert urls(sent[-1]) == urls(sent[-2])
            assert sent[-1][:-2] == sent[-2]
            first = ask("比较两段")
            assert first["focus_source"] == "compare"
            assert len(urls(sent[-1])) == 3
            assert [d["cache_status"] for d in first["focus_clips"]] == ["resize", "resize"]
            assert first["usage"]["local_video_tokens"] == 2304
            assert first["usage"]["video_tokens"] == 6912
            repeat = ask("哪一段更早？", "compare")
            assert [d["cache_status"] for d in repeat["focus_clips"]] == ["hit", "hit"]
            assert urls(sent[-1]) == urls(sent[-2]) and len(clips) == 5
            assert "focus.mp4" not in str(app.state.sessions.history(sid))
            # A new clip for a failed answer must not replace either remembered window.
            session = app.state.sessions.get(sid)
            history, windows = list(session.history), list(session.focus_windows)
            retained = set(app.state.clip_cache.items)
            fault = "broken-answer" if failover else "empty-answer"
            failed = client.post(path, json={"question": "00:20 " + fault})
            assert "event: error" in failed.text and "event: done" not in failed.text
            assert session.history == history and session.focus_windows == windows
            assert len(clips) == 6 and not clips[-1].exists()
            assert set(app.state.clip_cache.items) == retained
            assert all(not item.pins for item in app.state.clip_cache.items.values())
            offline = failover
            restored = ask("比较两段")
            assert restored["focus_source"] == "compare"
            assert restored["context"]["history_messages"] == len(history)
            assert session.worker_id == ("worker-1" if failover else "worker-0")
            assert "partial" not in str(sent[-1]) and fault not in str(sent[-1])
            assert urls(sent[-1]) == urls(sent[-3])
            assert client.delete(f"/v1/sessions/{sid}").status_code == 200
            assert not app.state.clip_cache.items and not any(p.exists() for p in clips)
        assert all(w.active_requests == 0 for w in app.state.workers.values())
