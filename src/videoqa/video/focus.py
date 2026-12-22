"""Extract one request-scoped, higher resolution video from an explicit time range."""

from __future__ import annotations

import asyncio
import math
import re
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from videoqa.api.schemas import FocusMetrics, VideoSampling
from videoqa.errors import VideoProbeError
from videoqa.video.probe import VideoMetadata, probe_video
from videoqa.video.sampling import VideoSampler
from videoqa.worker.protocol import FocusClip


_STAMP = re.compile(
    r"(?<!\d)(?<!\d:)(?:(?P<h>\d{1,2}):)?(?P<m>\d{1,3}):(?P<s>\d{2})(?!\d|:\d)"
    r"|(?<!\d)(?P<cn_m>\d{1,3})分(?P<cn_s>\d{1,2})秒"
)
_RANGE = re.compile(r"\s*(?:到|至|[-–—~～]|to)\s*", re.I)


def parse_window(question: str, duration_ms: int) -> tuple[int, int] | None:
    """Accept mm:ss, hh:mm:ss and Chinese minute/second timestamps."""
    text = question.replace("：", ":")
    stamps = list(_STAMP.finditer(text))
    if not stamps:
        return None
    if len(stamps) == 1 and (
        re.match(r"\s*(?:到|至|[-–—~～]|to)\s*\d+:", text[stamps[0].end():], re.I)
        or re.search(r"\d+:\d+\s*(?:到|至|[-–—~～]|to)\s*$", text[:stamps[0].start()], re.I)
    ):
        raise VideoProbeError("请将时间段两端都写成分:秒或时:分:秒。")
    if len(stamps) > 2 or (len(stamps) == 2 and not _RANGE.fullmatch(
        text[stamps[0].end():stamps[1].start()]
    )):
        raise VideoProbeError("请每轮指定一个时间点或一个连续时间段，例如 02:28 到 02:34。")

    def position(match: re.Match[str]) -> int:
        minutes = int(match["m"] or match["cn_m"])
        seconds = int(match["s"] or match["cn_s"])
        if seconds >= 60 or (match["h"] and minutes >= 60):
            raise VideoProbeError("时间戳格式错误，请使用分:秒或时:分:秒。")
        return (3600 * int(match["h"] or 0) + minutes * 60 + seconds) * 1000

    start = position(stamps[0])
    if start >= duration_ms:
        raise VideoProbeError("指定的时间点超出视频时长。")
    if len(stamps) == 1:
        start = max(0, min(start - 2000, duration_ms - 4000))
        return start, min(start + 4000, duration_ms)
    end = position(stamps[1])
    if end <= start or end > duration_ms:
        raise VideoProbeError("请检查时间段，结束时间应晚于开始时间且不超过视频时长。")
    return start, end


def plan_focus(meta: VideoMetadata, duration_ms: int, budget: int) -> VideoSampling:
    """Trade temporal density for detail on longer windows, normally at 2 fps for windows of 2–12 seconds."""
    if budget < 288:
        raise VideoProbeError("局部视觉预算不足，请减小最大输出长度。")
    pairs = min(max(2, duration_ms // 1000), 12, budget // 144)
    cells = min(768, budget // pairs)
    aspect = max(1 / 8, min(8, meta.width / meta.height))
    cols = max(2, round(math.sqrt(cells * aspect)))
    rows = max(2, round(math.sqrt(cells / aspect)))
    while cols * rows > cells:
        if abs((cols - 1) / rows - aspect) < abs(cols / (rows - 1) - aspect):
            cols -= 1
        else:
            rows -= 1
    return VideoSampling(frames=2 * pairs, width=28 * cols, height=28 * rows,
                         visual_budget=budget, estimated_video_tokens=pairs * cols * rows)


async def extract_focus(
    source: Path, question: str, budget: int, cleanup: ExitStack, sampler: VideoSampler
) -> tuple[FocusClip | None, FocusMetrics | None]:
    if not budget or not _STAMP.search(question.replace("：", ":")):
        return None, None
    clock = time.perf_counter()
    meta = await asyncio.to_thread(probe_video, source)
    window = parse_window(question, meta.duration_ms)
    if window is None:
        return None, None
    start, end = window
    plan = plan_focus(meta, end - start, budget)
    root = source.parent / "sampled"
    root.mkdir(exist_ok=True)
    path = Path(cleanup.enter_context(tempfile.TemporaryDirectory(dir=root))) / "focus.mp4"
    async with sampler.slot:
        await sampler.encode(source, path, end - start, plan, start_ms=start)
        verified = await asyncio.to_thread(probe_video, path)
        if (verified.width, verified.height, verified.frame_count) != (
            plan.width, plan.height, plan.frames
        ) or abs(verified.duration_ms - (end - start)) > 100:
            raise VideoProbeError("无法完整提取指定时间段。")
    clip = FocusClip(path=str(path), start_ms=start, end_ms=end)
    metrics = FocusMetrics(
        start_ms=start, end_ms=end, frames=plan.frames, width=plan.width, height=plan.height,
        processing_ms=round((time.perf_counter() - clock) * 1000, 2),
    )
    return clip, metrics
