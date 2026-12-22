import asyncio
from contextlib import ExitStack
from pathlib import Path

import pytest

from videoqa.errors import VideoProbeError
from videoqa.video.memory import ClipCache, select_windows
from videoqa.video.probe import VideoMetadata
from videoqa.video.sampling import VideoSampler
from videoqa.worker.client import build_chat_messages
from videoqa.worker.protocol import FocusClip, WorkerMessage

A, B = (148000, 154000), (0, 3000)


@pytest.mark.parametrize("question,mode,expected", [
    ("总结一下刚才那段", "auto", ("followup", [B])),
    ("那两个人在干什么？", "auto", ("followup", [B])),
    ("00:01 和 02:31 有什么不同？", "auto", ("compare", [(0, 4000), (149000, 153000)])),
    ("还有谁？", "auto", ("followup", [B])),
    ("第一段呢？", "auto", ("previous", [A])),
    ("哪组人数更多？", "auto", ("compare", [A, B])),
    ("回到02:28 到 02:34", "auto", ("timestamp", [A])),
    ("比较 02:28到02:34 和 00:00到00:03", "auto", ("compare", [A, B])),
    ("比较 00:01 和 02:31", "auto", ("compare", [(0, 4000), (149000, 153000)])),
    ("按视频中出现的先后顺序排列片段", "auto", ("global", [])),
    ("总结一下整个视频", "auto", ("global", [])),
    ("总结一下", "last", ("followup", [B])),
    ("衣服颜色", "compare", ("compare", [A, B])),
    ("刚才那段呢", "global", ("global", [])),
])
def test_memory_selection(question, mode, expected):
    assert select_windows(question, 600000, [A, B], True, mode) == expected


def test_memory_requires_prior_windows():
    assert select_windows("有人吗", 600000, [], False) == ("global", [])
    assert select_windows("还有谁", 600000, [A], False) == ("global", [])
    with pytest.raises(VideoProbeError):
        select_windows("哪一组人更多", 600000, [A], True, "compare")
    with pytest.raises(VideoProbeError):
        select_windows("还有谁", 600000, [], False, "last")


def test_repeat_replays_prefix_without_mutating_history():
    clip = FocusClip(path="/clip", start_ms=A[0], end_ms=A[1])
    initial = build_chat_messages([], question="02:28-02:34", video_path="/g",
                                  include_video=True, focus=[clip])
    history = [WorkerMessage(role="user", content=initial[0]["content"][:2], focus_windows=[A]),
               WorkerMessage(role="assistant", content="收到")]
    kwargs = dict(question="再看看", video_path="/g", include_video=False)
    repeated = build_chat_messages(history, **kwargs, focus=[clip])
    assert initial[0] == repeated[0]
    assert "/clip" not in str(history)
    other = FocusClip(path="/new", start_ms=B[0], end_ms=B[1])
    changed = build_chat_messages(history, **kwargs, focus=[other])
    assert "/new" not in str(changed[0]) and "/new" in str(changed[-1])
    assert "/clip" not in str(changed)
    assert changed[0]["content"] == history[0].content


@pytest.fixture
def fake_media(tmp_path, monkeypatch):
    source = tmp_path / "original.mp4"
    source.write_bytes(b"original")
    sampler = VideoSampler(4608)
    records = {source: VideoMetadata(600000, 1920, 1080, 24, "h264")}
    calls = []

    async def encode(src, path, ms, plan, *, start_ms=None):
        calls.append((src, start_ms))
        path.write_bytes(b"complete")
        records[path] = VideoMetadata(ms, plan.width, plan.height, 2, "h264", plan.frames)

    monkeypatch.setattr(sampler, "encode", encode)
    monkeypatch.setattr("videoqa.video.memory.probe_video", records.__getitem__)
    return source, sampler, calls


def test_cache_lru_lease_and_cleanup(fake_media):
    source, sampler, calls = fake_media
    cache = ClipCache(1)

    def get(session, cleanup, question="02:28到02:34"):
        _, entries, metrics = asyncio.run(cache.prepare(
            source, session, question, [], False, "auto", 2304, sampler, cleanup))
        cache.commit(entries)
        return entries[0].path, metrics[0].cache_status

    with ExitStack() as held:
        a, status = get("one", held)
        assert status == "miss"
        with ExitStack() as other:
            assert get("one", other, "2分28秒至2分34秒") == (a, "hit")
            b, status = get("two", other)
            assert status == "miss" and a != b and a.exists()
        assert len(cache.items) == 1 and b.exists()
    assert not a.exists() and len(calls) == 2
    b.unlink()
    with ExitStack() as stack:
        recreated, status = get("two", stack)
        assert status == "miss" and recreated != b
        cache.discard("two")
        assert recreated.exists()
    assert not recreated.exists() and not cache.items


def test_comparison_uses_cached_sources_then_cached_variants(fake_media):
    source, sampler, calls = fake_media
    cache = ClipCache(4)
    paths = []
    for q in ("02:28到02:34", "00:00-00:03", "比较两段", "比较两段"):
        with ExitStack() as stack:
            kind, entries, metrics = asyncio.run(cache.prepare(
                source, "s", q, [A, B], True, "auto", 2304, sampler, stack))
            if kind == "compare":
                assert [e.key.window for e in entries] == [A, B]
                assert sum(e.key.budget for e in entries) == 2304
                assert all(m.cache_status == ("resize" if len(paths) == 2 else "hit") for m in metrics)
            cache.commit(entries)
            paths.extend(e.path for e in entries)
    assert len(calls) == 4 and calls[2:] == [(p, None) for p in paths[:2]]
    assert paths[2:4] == paths[4:]
    cache.discard()
    assert not any(p.exists() for p in paths)


@pytest.mark.parametrize("exception", [VideoProbeError, asyncio.CancelledError])
def test_failed_cache_fill_is_not_published(fake_media, monkeypatch, exception):
    source, sampler, _ = fake_media
    cache = ClipCache(4)

    async def interrupt(src, target, *args, **kwargs):
        target.touch()
        raise exception()

    monkeypatch.setattr(sampler, "encode", interrupt)
    with pytest.raises(exception), ExitStack() as cleanup:
        asyncio.run(cache.prepare(source, "s", "00:01", [], False, "auto", 2304, sampler, cleanup))
    assert not cache.items and not list((source.parent / "sampled").iterdir())


def test_session_content_and_focus_key_are_separate():
    first = WorkerMessage(role="user", content="第一段", focus_windows=[A])
    assert first.model_dump() == {"role": "user", "content": "第一段"}
    clip_a = FocusClip(path="/a", start_ms=A[0], end_ms=A[1])
    clip_b = FocusClip(path="/b", start_ms=B[0], end_ms=B[1])
    history = [first, WorkerMessage(role="assistant", content="绿色的车子"),
               WorkerMessage(role="user", content="第二段", focus_windows=[B]),
               WorkerMessage(role="assistant", content="蓝色的船只")]
    request = build_chat_messages(history, question="比较两段", video_path="/g",
                                  include_video=False, focus=[clip_a, clip_b])
    assert "绿色的车子" in str(request[-1]) and "蓝色的船只" in str(request[-1])
    assert str(request[-1]).index("绿色的车子") < str(request[-1]).index("蓝色的船只")
    trimmed = build_chat_messages(history[2:], question="比较两段", video_path="/g",
                                  include_video=False, focus=[clip_a, clip_b])
    assert "绿色的车子" not in str(trimmed) and "蓝色的船只" in str(trimmed)


def test_disabled_file_cache_does_not_keep_files(fake_media):
    source, sampler, _ = fake_media
    cache = ClipCache(0)
    with ExitStack() as cleanup:
        _, entries, _ = asyncio.run(cache.prepare(
            source, "sess", "00:02", [], False, "auto", 2304, sampler, cleanup))
        cache.commit(entries)
        assert entries[0].path.is_file()
    assert not entries[0].path.exists() and not cache.items


async def _turn(cache, media, question, remembered=(), session="s"):
    source, sampler, _ = media
    with ExitStack() as cleanup:
        _, entries, metrics = await cache.prepare(
            source, session, question, list(remembered), True, "auto", 2304, sampler, cleanup)
        cache.commit(entries)
        return [m.cache_status for m in metrics]


async def _drain(cache):
    if cache.pending:
        await asyncio.wait_for(asyncio.gather(*cache.pending.values()), 3)
    assert not cache.pending


@pytest.mark.parametrize("policy,count", [("disabled", 0), ("always", 1), ("on_pair", 0)])
def test_prefetch_delivery_and_reuse(fake_media, policy, count):
    async def run():
        source, sampler, calls = fake_media
        cache = ClipCache(4, policy)
        assert await _turn(cache, fake_media, "02:28到02:34") == ["miss"]
        await _drain(cache)
        assert len(calls) == len(cache.items) == 1 + count
        assert await _turn(cache, fake_media, "颜色呢", [A]) == ["hit"]
        assert len(calls) == 1 + count and not cache.pending
        assert await _turn(cache, fake_media, "00:00到00:03", [A]) == ["miss"]
        await _drain(cache)
        enabled = policy != "disabled"
        assert len(calls) == (4 if enabled else 2)
        statuses = await _turn(cache, fake_media, "比较两段", [A, B])
        assert statuses == (["prefetch"] if enabled else ["resize"]) * 2
        assert await _turn(cache, fake_media, "比较两段", [A, B]) == ["hit", "hit"]
        assert len(calls) == 4
        assert {src for src, seek in calls if seek is None} == {
            v.path for v in cache.items.values() if v.key.budget == 2304}
        assert not any(v.speculative for v in cache.items.values())
        await cache.clear()
        assert not any((source.parent / "sampled").iterdir())
    asyncio.run(run())


def test_prefetch_join_inflight_and_failed_fallback(fake_media, monkeypatch):
    async def run():
        _, sampler, calls = fake_media
        cache = ClipCache(4, "on_pair")
        started, release = asyncio.Event(), asyncio.Event()
        encode = sampler.encode
        attempts = []

        async def block(src, dst, ms, plan, *, start_ms=None):
            if start_ms is None:
                attempts.append(src)
                if len(attempts) == 1:
                    started.set()
                    await release.wait()
                elif len(attempts) == 2:
                    dst.touch()
                    raise VideoProbeError("failed background transcode")
            await encode(src, dst, ms, plan, start_ms=start_ms)

        monkeypatch.setattr(sampler, "encode", block)
        await _turn(cache, fake_media, "02:28到02:34")
        await _turn(cache, fake_media, "00:00到00:03", [A])
        await asyncio.wait_for(started.wait(), 1)
        waiter = asyncio.create_task(_turn(cache, fake_media, "比较两段", [A, B]))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert len(cache.pending) == 2
        request = asyncio.create_task(_turn(cache, fake_media, "比较两段", [A, B]))
        await asyncio.sleep(0)
        release.set()
        assert await asyncio.wait_for(request, 2) == ["wait", "resize"]
        assert len(calls) == 4 and attempts[0] != attempts[1] == attempts[2]
        assert len(cache.items) == 4 and not cache.pending
        await cache.clear()
    asyncio.run(run())


@pytest.mark.parametrize("action", ["abort", "delete", "shutdown"])
def test_prefetch_lifecycle(fake_media, monkeypatch, action):
    async def run():
        source, sampler, _ = fake_media
        cache = ClipCache(4, "always")
        encode = sampler.encode
        started = asyncio.Event()

        async def hold(src, dst, ms, plan, *, start_ms=None):
            await encode(src, dst, ms, plan, start_ms=start_ms)
            if start_ms is None:
                started.set()
                if action != "abort":
                    await asyncio.Event().wait()

        monkeypatch.setattr(sampler, "encode", hold)
        with ExitStack() as cleanup:
            _, clips, _ = await cache.prepare(
                source, "s", "02:31", [], False, "auto", 2304, sampler, cleanup)
            await asyncio.wait_for(started.wait(), 1)
            assert len(cache.pending) == 1 and not cache.items
            if action != "abort":
                cache.commit(clips)
        if action == "abort":
            await asyncio.gather(*cache.pending.values(), return_exceptions=True)
        else:
            await asyncio.wait_for(cache.clear("s" if action == "delete" else None), 2)
        assert not cache.items and not cache.pending and not sampler.slot.locked()
        assert not any((source.parent / "sampled").iterdir())
    asyncio.run(run())


@pytest.mark.parametrize("capacity", [0, 1, 2])
def test_unused_previews_yield_to_demand(fake_media, capacity):
    async def run():
        cache = ClipCache(capacity, "always")
        await _turn(cache, fake_media, "02:28到02:34")
        await _drain(cache)
        assert len(cache.items) == capacity
        await _turn(cache, fake_media, "00:00到00:03", [A])
        await _drain(cache)
        assert len(cache.items) == capacity
        assert all(k.budget == 2304 for k in cache.items)
        await cache.clear()
    asyncio.run(run())


def test_invalid_prefetch_mode():
    with pytest.raises(ValueError, match="comparison_prefetch"):
        ClipCache(4, "unknown")


def test_local_question_follows_frames_and_replays_without_copying_media():
    clip = FocusClip(path="/clip", start_ms=A[0], end_ms=A[1])
    args = dict(video_path="/g", include_video=False, focus=[clip])
    question = "这里看见什么？"
    initial = build_chat_messages([], question=question, **args)
    parts = initial[0]["content"]
    assert [p["type"] for p in parts].count("video_url") == 1
    assert next(i for i, p in enumerate(parts) if p["type"] == "video_url") < next(
        i for i, p in enumerate(parts) if question in p.get("text", "")
    )
    history = [WorkerMessage(role="user", content=question, focus_windows=[A]),
               WorkerMessage(role="assistant", content="手套")]
    repeat = build_chat_messages(history, question="什么颜色？", **args)
    assert repeat[0] == initial[0]
    assert "/clip" not in str(repeat[-1]) and "/clip" not in str(history)


def test_pair_labels_follow_request_order_not_clock_order():
    later, earlier = sorted([A, B], reverse=True)
    pair = [FocusClip(path=f"/{i}", start_ms=start, end_ms=end)
            for i, (start, end) in enumerate((later, earlier))]
    parts = build_chat_messages([], question="比较这两段", video_path="/g",
                                include_video=False, focus=pair)[0]["content"]
    for i, letter in enumerate("AB"):
        label = next(j for j, part in enumerate(parts) if f"片段{letter}" in part.get("text", ""))
        assert parts[label+1]["video_url"]["url"] == f"file:///{i}"
        assert f"{pair[i].start_ms / 1000:g} 到 {pair[i].end_ms / 1000:g} 秒" in parts[label]["text"]
