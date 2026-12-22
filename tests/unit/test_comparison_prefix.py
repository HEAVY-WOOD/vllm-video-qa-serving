import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from videoqa.api.app import create_app
from videoqa.gateway.comparison import ComparisonWarmer
from videoqa.gateway.session_registry import SessionState
from videoqa.observability.metrics import GatewayMetrics
from videoqa.video.memory import Key
from videoqa.worker.client import VLLMWorkerClient, build_chat_messages, build_openai_chat_request
from videoqa.worker.protocol import FocusClip, PromptCount, WorkerMessage
from videoqa.worker.runtime import RealVLLMWorker

A, B = (12000, 15000), (0, 3000)
clips = [FocusClip(start_ms=a, end_ms=b, path=f"/{a}.mp4") for a, b in [A, B]]
question = "比较两段"
base = [{"type": "video_url", "video_url": {"url": "file:///g"}},
        {"type": "text", "text": question}]


def test_pair_order_preserves_global_and_history():
    args = dict(video_path="/g", include_video=True, focus=clips)
    legacy = build_chat_messages([], question=question, **args)
    moved = build_chat_messages([], question=question, pair_first=True, **args)
    dummy = build_chat_messages([], question="。", pair_first=True, **args)
    assert legacy[0]["content"][:2] == base
    assert moved[0]["content"][0] == base[0]
    assert moved[0]["content"][1:-1] == legacy[0]["content"][2:]
    assert moved[0]["content"][-1]["text"] == "\n" + question
    assert dummy[0]["content"][:-1] == moved[0]["content"][:-1]
    history = [WorkerMessage(role="user", content=base, focus_windows=[A, B]),
               WorkerMessage(role="assistant", content="回答")]
    original = copy.deepcopy(history)
    next_turn = build_chat_messages(history, question="继续比较", video_path="/g",
                                    include_video=False, focus=clips, pair_first=True)
    assert next_turn[0] == moved[0]
    assert "/g" not in str(next_turn[-1])
    assert history == original
    args['focus'] = clips[:1]
    assert build_chat_messages([], question="q", **args) == build_chat_messages(
        [], question="q", pair_first=True, **args)


@pytest.mark.parametrize("scenario,expected", [
    ("ready", "completed"), ("slot", "busy"), ("remote", "busy"),
    ("late", "stale"), ("tokenizing", "stale"), ("failover", "stale"),
    ("missing", "missing"), ("budget", "budget"), ("visual", "budget"),
    ("failed", "failed"), ("cancel", "cancelled"), ("timeout", "timeout"),
])
def test_background_lifecycle(scenario, expected):
    async def run():
        key = Key("s", Path("/src"), (1, 2, 3), B, 2304)
        session = SessionState("s", "v", "qwen", "w", [A, B], turn_count=2)
        session.history = [WorkerMessage(role="user", content=base, focus_windows=[A]),
                           WorkerMessage(role="assistant", content="收到")]
        before = copy.deepcopy(session.history)
        unpinned = []
        entered = asyncio.Event()

        def find(k, lease):
            assert k.budget == 1152 and k.session == "s"
            if scenario == "missing" and k.window == B:
                return None
            lease.callback(unpinned.append, k)
            return SimpleNamespace(path=Path(f"/{k.window[0]}.mp4"), key=k)

        async def count(history, **kwargs):
            assert history == before and kwargs["question"] == "。" and kwargs["pair_first"]
            if scenario == "tokenizing":
                session.turn_count += 1
            return PromptCount(count=8100 if scenario == "budget" else 7000,
                               video_counts=[4608, 1100, 1200 if scenario == "visual" else 1100])

        async def generate(req):
            assert req.max_tokens == 1 and not req.stream and worker.active_requests == 1
            content = build_openai_chat_request(req)["messages"][-1]["content"]
            assert content[-1]["text"] == "\n。"
            assert [p["video_url"]["url"] for p in content if p["type"] == "video_url"] == [
                "file:///12000.mp4", "file:///0.mp4"]
            entered.set()
            if scenario in ("cancel", "timeout"):
                await asyncio.Event().wait()
            if scenario == "failed":
                raise RuntimeError("worker failed")
            return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=7000))

        client = SimpleNamespace(idle_for_prefill=AsyncMock(return_value=scenario != "remote"),
                                 tokenize=count, generate=AsyncMock(side_effect=generate))
        worker = RealVLLMWorker(SimpleNamespace(worker_id="w", enable_prefix_caching=True), client=client)
        worker.ready = True
        warmer = ComparisonWarmer(SimpleNamespace(find=find), GatewayMetrics(), 128)
        warmer.delay = 0
        warmer.timeout = 0.1 if scenario == "timeout" else 2
        if scenario == "slot":
            await worker.acquire()
        warmer.schedule(worker, session, 2, key, 8192, 4608)
        first = warmer.jobs["w"][1]
        if scenario == "late":
            session.turn_count += 1
        if scenario == "failover":
            session.worker_id = "another"
        if scenario == "cancel":
            await asyncio.wait_for(entered.wait(), 1)
            warmer.schedule(worker, session, 2, key, 8192, 4608)
            assert warmer.jobs["w"][1] is first
            await warmer.clear("other")
            assert not first.done()
            await warmer.clear("s")
        else:
            await asyncio.wait_for(first, 3)
        if scenario == "slot":
            assert worker.active_requests == 1
            worker.release()
        assert not warmer.jobs and worker.active_requests == 0 and worker.idle_for_prefill()
        assert session.history == before and session.status == "active"
        assert client.generate.await_count == int(scenario in ("ready", "cancel", "timeout", "failed"))
        if client.generate.await_count:
            assert len(unpinned) == 2
        assert f'outcome="{expected}"' in warmer.metrics.exposition()[0].decode()

    asyncio.run(run())


@pytest.mark.parametrize("sample,ok", [
    ("", False), ("vllm:num_requests_running 0", False),
    ('vllm:num_requests_running{engine="0"} 0\nvllm:num_requests_waiting 1', False),
    ('vllm:num_requests_running{engine="0"} 0\nvllm:num_requests_waiting 0', True),
])
def test_fail_closed_on_unavailable_load_metrics(sample, ok):
    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, text=sample))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            adapter = VLLMWorkerClient(worker_id="w", endpoint="http://test", client=client)
            assert await adapter.idle_for_prefill() is ok
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["unknown", "precompute", "preemptible"])
def test_invalid_or_unsupported_policy(mode, tmp_path):
    config = tmp_path / "server.yaml"
    config.write_text(f"runtime:\n  data_root: {tmp_path}\ncontext:\n  comparison_prefix: {mode}\n")
    with pytest.raises(ValueError, match="comparison_prefix"):
        create_app(config)


def test_first_checkpoint_uses_pair_label_and_preserves_the_prior_answer():
    hist = [WorkerMessage(role="user", content=base, focus_windows=[A]),
            WorkerMessage(role="assistant", content="这是七个人的合影。")]
    original = copy.deepcopy(hist)
    args = dict(history=hist, question=question, video_path="/g", include_video=False,
                focus=clips, pair_first=True)
    short = build_chat_messages(**args, first_clip_only=True)
    full = build_chat_messages(**args)
    assert short[:-1] == full[:-1] and hist == original
    assert short[-1]["content"] == full[-1]["content"][:2]
    assert "这是七个人的合影" in short[-1]["content"][0]["text"]
    assert short[-1]["content"][1]["type"] == "video_url"
    with pytest.raises(ValueError, match="ordered comparison"):
        build_chat_messages(**dict(args, focus=clips[:1]), first_clip_only=True)
    hist[0].focus_windows = [A, B]
    with pytest.raises(ValueError, match="existing conversation"):
        build_chat_messages(**args, first_clip_only=True)


@pytest.mark.parametrize("event,outcome,calls", [
    ("quiet", "completed", 2), ("same", "yielded", 1), ("other", "yielded", 1),
    ("withdrawn", "yielded", 1), ("first_check", "stale", 0),
    ("pair_check", "yielded", 1), ("over_budget", "budget", 1),
    ("mismatch", "mismatch", 1), ("late", "completed", 2),
    ("failure", "failed", 2), ("first_budget", "budget", 0),
])
def test_foreground_checkpoint(event, outcome, calls):
    async def run():
        key = Key("s", Path("/src"), (1, 2, 3), B, 2304)
        session = SessionState("s", "v", "qwen", "w", [A, B], turn_count=2)
        pinned, submitted, waiting = set(), [], []

        def find(k, lease):
            pinned.add(k.window)
            lease.callback(pinned.remove, k.window)
            return SimpleNamespace(path=Path(f"/{k.window[0]}.mp4"), key=k)

        async def count(history, **kwargs):
            short = kwargs.get("first_clip_only", False)
            if event == ("first_check" if short else "pair_check"):
                await worker.acquire()
                worker.release()
            if short:
                return PromptCount(count=5800, video_counts=[4608, 1200 if event == "first_budget" else 1100])
            return PromptCount(count=8100 if event == "over_budget" else 7000,
                               video_counts=[4608, 1100, 1100])

        async def generate(req):
            assert worker.active_requests == 1 and pinned == {A, B}
            assert not req.stream and req.max_tokens == 1
            submitted.append(req)
            if (req.first_clip_only and event in ("same", "other", "withdrawn")
                    or not req.first_clip_only and event == "late"):
                if event == "same":
                    session.turn_count += 1
                waiter = asyncio.create_task(worker.acquire())
                await asyncio.sleep(0)
                assert not waiter.done()  # A running stage still owns the slot.
                if event == "withdrawn":
                    waiter.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await waiter
                else:
                    waiting.append(waiter)
            if not req.first_clip_only and event == "failure":
                raise IOError("unavailable")
            length = 5800 if req.first_clip_only else 7000
            return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=length + (event == "mismatch")))

        client = SimpleNamespace(idle_for_prefill=AsyncMock(return_value=True),
                                 tokenize=count, generate=generate)
        worker = RealVLLMWorker(SimpleNamespace(worker_id="w", enable_prefix_caching=True), client=client)
        worker.ready = True
        warmer = ComparisonWarmer(SimpleNamespace(find=find), GatewayMetrics(), 128, preemptible=True)
        warmer.delay = 0
        warmer.schedule(worker, session, 2, key, 8192, 4608)
        await asyncio.wait_for(warmer.jobs["w"][1], 1)
        for waiter in waiting:
            await asyncio.wait_for(waiter, 1)
            assert worker.active_requests == 1
            worker.release()
        assert not warmer.jobs and not pinned and not session.history and worker.idle_for_prefill()
        assert worker.active_requests == 0
        assert [r.first_clip_only for r in submitted] == [True, False][:calls]
        assert len({r.request_id for r in submitted}) == calls
        assert f'outcome="{outcome}"' in warmer.metrics.exposition()[0].decode()

    asyncio.run(run())
