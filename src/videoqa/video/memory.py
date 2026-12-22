"""Session-local interval memory and a gateway-wide bound on cached files."""
from __future__ import annotations

import asyncio
import logging
import re
import tempfile
import time
from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path

from videoqa.api.schemas import FocusMetrics
from videoqa.errors import VideoProbeError
from videoqa.video.focus import _STAMP, parse_window, plan_focus
from videoqa.video.probe import VideoMetadata, probe_video
from videoqa.video.sampling import VideoSampler
from videoqa.worker.protocol import FocusClip

Window = tuple[int, int]
_WHOLE = re.compile(r"全片|整个视频|整段视频|全视频|从头到尾|总体|整体|总结一下[。！？?]?$|总结视频|按.*先后顺序排列|whole video|entire video", re.I)
_PAIR = re.compile(r"两[段组处]|两个(?:片段|时间段|画面|镜头)|这俩|对比|比较(?=一下|刚才|之前|这|上|\s*\d+:)|跟刚才|和刚才|与刚才|和上一段|与上一段|相比|哪一?[段组].{0,8}(?:更|多|少)|compare|both clips", re.I)
_PREVIOUS = re.compile(r"前一段|倒数第二段|第一段|第一组|earlier clip|first clip", re.I)


def select_windows(question: str, duration: int, remembered: list[Window],
                   active: bool, mode: str = "auto") -> tuple[str, list[Window]]:
    """Keep request order, not video clock order. A summary stops implicit carryover."""
    if mode == "global":
        return "global", []
    stamps = list(_STAMP.finditer(question.replace("：", ":")))
    compare = mode == "compare" or (mode == "auto" and _PAIR.search(question))
    if mode == "auto" and not stamps and _WHOLE.search(question):
        return "global", []
    if mode in ("auto", "compare") and len(stamps) in (2, 4):
        # Split only on an explicit conjunction between two points or ranges.
        a, b = stamps[len(stamps) // 2 - 1:len(stamps) // 2 + 1]
        if re.fullmatch(r"\s*(?:和|与|跟|、|以及|对比|vs\.?|and)\s*",
                        question[a.end():b.start()], re.I):
            left = parse_window(question[:a.end()], duration)
            right = parse_window(question[b.start():], duration)
            if left and right and left != right:
                return "compare", [left, right]
            raise VideoProbeError("请选择两个不同的片段。")
    window = parse_window(question, duration)
    if window and mode != "compare" and not (compare and remembered and
            re.search(r"跟刚才|和刚才|与刚才|和上[个一]段|和上一段|与上一段|相比", question)):
        return "timestamp", [window]
    if compare:
        pair = [w for w in remembered if w != window]
        if window:
            pair.append(window)
        if len(pair) < 2:
            if mode == "compare" or remembered or window:
                raise VideoProbeError("比较需要两个不同的时间段，请先依次指定片段。")
            return "global", []
        return "compare", pair[-2:]
    if mode == "last" and not remembered:
        raise VideoProbeError("请先指定一个视频时间段。")
    if remembered and (active or mode == "last"):
        if mode == "auto" and len(remembered) > 1 and _PREVIOUS.search(question):
            return "previous", [remembered[-2]]
        return "followup", [remembered[-1]]
    return "global", []


@dataclass(frozen=True)
class Key:
    session: str
    source: Path
    version: tuple[int, int, int]
    window: Window
    budget: int


@dataclass
class Entry:
    key: Key
    meta: VideoMetadata
    directory: tempfile.TemporaryDirectory
    pins: int = 0
    retained: bool = False
    speculative: bool = False
    committed: asyncio.Event | None = None

    @property
    def path(self) -> Path:
        return Path(self.directory.name) / "focus.mp4"

    def pin(self, cleanup: ExitStack) -> None:
        self.pins += 1
        cleanup.callback(self.release)

    def release(self) -> None:
        self.pins -= 1
        if not self.pins and not self.retained:
            self.directory.cleanup()

    def retire(self) -> None:
        self.retained = False
        if not self.pins:
            self.directory.cleanup()


class ClipCache:
    """Bounded LRU. Readers hold leases until the SSE response closes."""

    def __init__(self, capacity: int, prefetch: str = "disabled"):
        if capacity < 0:
            raise ValueError("local_cache_entries must be nonnegative")
        if prefetch not in ("disabled", "always", "on_pair"):
            raise ValueError("invalid comparison_prefetch policy")
        self.prefetch = prefetch
        self.pending: dict[Key, asyncio.Task] = {}
        self.capacity = capacity
        self.items: OrderedDict[Key, Entry] = OrderedDict()

    def find(self, key: Key, cleanup: ExitStack) -> Entry | None:
        item = self.items.get(key)
        if item is not None:
            if not item.path.is_file():
                self.items.pop(key).retire()
                return None
            self.items.move_to_end(key)
            item.pin(cleanup)
        return item

    def commit(self, entries: list[Entry]) -> None:
        for item in entries:
            old = self.items.pop(item.key, None)
            if old and old is not item:
                old.retire()
            self.items[item.key] = item
            item.retained = True
            item.speculative = False
            if item.committed is not None:
                item.committed.set()
        while len(self.items) > self.capacity:
            # Unused comparison copies are cheaper to replace than demanded files.
            victim = next((k for k, v in self.items.items() if v.speculative), next(iter(self.items)))
            self.items.pop(victim).retire()

    def discard(self, session: str | None = None) -> None:
        for key, task in list(self.pending.items()):
            if session is None or key.session == session:
                task.cancel()
        for key in list(self.items):
            if session is None or key.session == session:
                self.items.pop(key).retire()

    async def clear(self, session: str | None = None) -> None:
        self.discard(session)
        tasks = [t for k, t in self.pending.items() if session is None or k.session == session]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def _build(key: Key, meta: VideoMetadata, full: Entry | None,
                     sampler: VideoSampler, cleanup: ExitStack) -> Entry:
        begin, end = key.window
        plan = plan_focus(meta, end - begin, key.budget)
        root = key.source.parent / "sampled"
        root.mkdir(exist_ok=True)
        item = Entry(key, meta, tempfile.TemporaryDirectory(prefix="clip-", dir=root))
        item.pin(cleanup)
        async with sampler.slot:
            await sampler.encode(full.path if full else key.source, item.path, end - begin,
                                 plan, start_ms=None if full else begin)
            result = await asyncio.to_thread(probe_video, item.path)
            if ((result.width, result.height, result.frame_count) !=
                    (plan.width, plan.height, plan.frames)
                    or abs(result.duration_ms - (end - begin)) > 100):
                raise VideoProbeError("无法完整提取指定时间段。")
        return item

    async def _generate(self, full: Entry, key: Key, sampler: VideoSampler,
                        committed: asyncio.Event) -> None:
        try:
            with ExitStack() as lease:
                if not full.path.is_file():
                    return
                full.pin(lease)
                item = await self._build(key, full.meta, full, sampler, lease)
                # A failed /tokenize or interrupted SSE must never warm this cache.
                await committed.wait()
                if (self.items.get(full.key) is not full or key in self.items
                        or len(self.items) >= self.capacity):
                    return
                item.retained = item.speculative = True
                self.items[key] = item
        except Exception:
            logging.getLogger(__name__).warning("Comparison prefetch failed", exc_info=True)

    def _schedule(self, item: Entry, remembered: list[Window], sampler: VideoSampler,
                  cleanup: ExitStack) -> None:
        if self.prefetch == "disabled" or self.capacity < 2:
            return
        sources = [item]
        if self.prefetch == "on_pair":
            prior = next((w for w in reversed(remembered) if w != item.key.window), None)
            previous = self.items.get(replace(item.key, window=prior)) if prior else None
            if not previous:
                return
            sources.insert(0, previous)
        gate = item.committed = asyncio.Event()
        for full in sources:
            key = replace(full.key, budget=full.key.budget // 2)
            # Reserve a slot for the foreground file. Never queue unbounded work.
            if (key in self.items or key in self.pending or len(self.pending) >= 2
                    or len(self.items) + len(self.pending) + 2 > self.capacity):
                continue
            task = asyncio.create_task(self._generate(full, key, sampler, gate),
                                       name="comparison-prefetch")
            self.pending[key] = task
            task.add_done_callback(lambda done, k=key: self.pending.pop(k, None))
            cleanup.callback(self._cancel_uncommitted, gate, task)

    @staticmethod
    def _cancel_uncommitted(gate: asyncio.Event, task: asyncio.Task) -> None:
        if not gate.is_set() and not task.done():
            task.cancel()

    async def prepare(self, source: Path, session: str, question: str, remembered: list[Window],
                      active: bool, mode: str, budget: int, sampler: VideoSampler,
                      cleanup: ExitStack) -> tuple[str, list[Entry], list[FocusMetrics]]:
        if mode == "global" or (not remembered and mode == "auto" and
                                not _STAMP.search(question.replace("：", ":"))):
            return "global", [], []
        start = time.perf_counter()
        stat = source.stat()
        version = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        meta = next((v.meta for k, v in reversed(self.items.items())
                     if (k.session, k.source, k.version) == (session, source, version)), None)
        if meta is None:
            meta = await asyncio.to_thread(probe_video, source)
        kind, windows = select_windows(question, meta.duration_ms, remembered, active, mode)
        entries, details = [], []
        for window in windows:
            key = Key(session, source, version, window, budget // len(windows))
            begin, end = window
            # Keep temporal coverage when sharing the local budget across two views.
            plan = plan_focus(meta, end - begin, key.budget)
            item = self.find(key, cleanup)
            status = "hit"
            if item is None and len(windows) == 2 and key in self.pending:
                # A cancelled waiter must not cancel a shared encoder.
                await asyncio.wait([self.pending[key]])
                item = self.find(key, cleanup)
                status = "wait"
            elif item is not None and item.speculative:
                status = "prefetch"
            if item is None:
                full = self.find(replace(key, budget=budget), cleanup) if len(windows) == 2 else None
                status = "resize" if full else "miss"
                item = await self._build(key, meta, full, sampler, cleanup)
                if len(windows) == 1:
                    self._schedule(item, remembered, sampler, cleanup)
            entries.append(item)
            now = time.perf_counter()
            details.append(FocusMetrics(
                start_ms=begin, end_ms=end, frames=plan.frames, width=plan.width,
                height=plan.height, processing_ms=round((now - start) * 1000, 2),
                cache_status=status,
            ))
            start = now
        return kind, entries, details


def as_clips(entries: list[Entry]) -> list[FocusClip]:
    return [FocusClip(path=str(e.path), start_ms=e.key.window[0], end_ms=e.key.window[1])
            for e in entries]
