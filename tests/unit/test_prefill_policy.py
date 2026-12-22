import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from videoqa.api.app import create_app
from videoqa.gateway.comparison import ComparisonWarmer
from videoqa.gateway.prefill_policy import PrefillPolicy
from videoqa.gateway.session_registry import SessionState
from videoqa.observability.metrics import GatewayMetrics
from videoqa.video.memory import Key
from videoqa.worker.client import VLLMWorkerClient
from videoqa.worker.protocol import PromptCount
from videoqa.worker.runtime import RealVLLMWorker

PAIR = [(10, 20), (30, 40)]


def decision(policy, usage=0.0):
    return policy.decide("next", 0.1, 2304, 33520, usage, 8192)


def learn(policy, gap, rival=False):
    policy.track("s", 2, PAIR, 0, 0.1)
    if rival:
        assert policy.arrival("r", 1, 0.35) is None
    item = policy.arrival("s", 3, gap)
    assert item and policy.finish(item, PAIR, gap)


def test_cold_start_resolves_even_skipped_candidates():
    policy = PrefillPolicy()
    first = decision(policy)
    assert first.reason == "low_value" and first.probability == 0.5
    learn(policy, 1.5)
    assert decision(policy).reason == "admit"
    assert decision(policy).probability == pytest.approx(2/3)
    assert decision(policy, .85).reason == "capacity"
    policy.completed(1.4)
    assert policy.cost == pytest.approx(1.0)
    policy.track("s", 2, PAIR, 2, 0.1)
    assert policy.close("s", 3) and not policy.close("s", 4)
    assert decision(policy).probability == .5


def test_pressure_and_wait_are_real_costs():
    quick, loaded, idle = PrefillPolicy(), PrefillPolicy(), PrefillPolicy()
    for _ in range(5):
        learn(quick, .5)
        learn(loaded, 1.5, True)
        learn(idle, 1.5)
    assert decision(loaded).reason == "contention"
    assert decision(quick).score_seconds < 0 < decision(idle).score_seconds
    assert decision(loaded).blocking_seconds == pytest.approx(.65)
    assert decision(idle, .5).kv_fraction > decision(idle).kv_fraction


def test_censored_candidates_and_out_of_order_turns():
    p = PrefillPolicy()
    p.track("s", 2, PAIR, 0, .1)
    assert not p.close("s", 61) and not p.history
    p.track("s", 4, PAIR, 70, .1)
    assert p.arrival("s", 6, 72) is None and not p.history
    p.track("s", 6, PAIR, 80, .1)
    item = p.arrival("s", 7, 81)
    assert not p.finish(item, PAIR[::-1], 81)
    assert not p.close("s", 82)
    assert len(p.history) == 1 and not p.history[0].compared


def test_bounded_state():
    p = PrefillPolicy()
    for i in range(200):
        p.track(str(i), 2, PAIR, 0, .1)
    assert len(p.pending) == 128 and "0" not in p.pending
    for i in range(200):
        p.close(str(i), 2)
    assert len(p.history) == 32 and not p.pending


@pytest.mark.parametrize("variant", ["ok", "duplicate", "missing", "waiting", "nan", "http"])
def test_load_snapshot(variant):
    async def run():
        data = ('vllm:num_requests_running{engine="0"} 0\n'
                'vllm:num_requests_waiting 0\n'
                'vllm:kv_cache_usage_perc 0.20\n'
                'vllm:cache_config_info{kv_cache_size_tokens="33520"} 1\n')
        if variant == "missing":
            data = data.split("vllm:cache_config_info")[0]
        if variant == "duplicate":
            data += data
        if variant == "waiting":
            data = data.replace("waiting 0", "waiting 1")
        if variant == "nan":
            data = data.replace("0.20", "NaN")
        mock = httpx.MockTransport(lambda r: httpx.Response(503 if variant == "http" else 200, text=data))
        async with httpx.AsyncClient(transport=mock, base_url="http://test") as http:
            c = VLLMWorkerClient(worker_id="w", endpoint="http://test", client=http)
            assert await c.idle_kv_capacity() == ((33520, .2) if variant == "ok" else None)
    asyncio.run(run())


@pytest.mark.parametrize("variant", ["cold", "ready", "load", "missing", "failover", "busy"])
def test_policy_lifecycle(variant):
    async def run():
        def find(k, lease):
            return SimpleNamespace(path=Path("/clip.mp4"), key=k)
        client = SimpleNamespace(
            idle_for_prefill=AsyncMock(return_value=True),
            idle_kv_capacity=AsyncMock(return_value=None if variant == "missing" else
                                       (33520, .95 if variant == "load" else 0.0)),
            tokenize=AsyncMock(return_value=PromptCount(count=7000, video_counts=[4608, 1100, 1100])),
            generate=AsyncMock(return_value=SimpleNamespace(usage=SimpleNamespace(prompt_tokens=7000))),
        )
        worker = RealVLLMWorker(SimpleNamespace(worker_id="w", enable_prefix_caching=True), client=client)
        worker.ready = True
        s = SessionState("s", "v", "qwen", "w", list(PAIR), turn_count=2)
        key = Key("s", Path("/video"), (1, 2, 3), PAIR[1], 2304)
        warmer = ComparisonWarmer(SimpleNamespace(find=find), GatewayMetrics(), 128, cost_aware=True)
        warmer.delay = 0
        p = warmer.policies["w"] = PrefillPolicy()
        if variant != "cold":
            learn(p, 1.5)
        if variant == "busy":
            await worker.acquire()
        warmer.schedule(worker, s, 2, key, 8192, 4608)
        if variant == "failover":
            await warmer.clear("s", abandon=True)
            assert not p.pending and len(p.history) == 1
        else:
            await asyncio.wait_for(warmer.jobs["w"][1], 1)
            assert "s" in p.pending
            await warmer.clear("s")
            assert not p.pending and not p.history[-1].compared
        if variant == "busy":
            assert worker.active_requests == 1
            worker.release()
        assert client.generate.await_count == client.tokenize.await_count == int(variant == "ready")
        assert not worker.active_requests and not s.history and not warmer.jobs
    asyncio.run(run())


def test_cost_aware_requires_real_workers(tmp_path):
    config = tmp_path / "server.yaml"
    config.write_text(f"runtime:\n  data_root: {tmp_path}\ncontext:\n  comparison_prefix: cost_aware\n")
    with pytest.raises(ValueError, match="comparison_prefix"):
        create_app(config)


def test_rival_burst_and_recovery():
    p = PrefillPolicy()
    for _ in range(8):
        learn(p, 1.5)
    assert decision(p).reason == "admit"
    for _ in range(2):
        learn(p, 1.5, rival=True)
    assert decision(p).reason == "contention"
    for _ in range(2):
        learn(p, 1.5)
    assert decision(p).reason == "admit"
