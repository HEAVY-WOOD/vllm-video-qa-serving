"""Time-preserving, budgeted video inputs for Qwen2.5-VL."""

from __future__ import annotations

import asyncio
import math
import os
import tempfile
import time
from pathlib import Path

from videoqa.api.schemas import VideoSampling
from videoqa.errors import VideoProbeError, VideoValidationError
from videoqa.video.probe import VideoMetadata, probe_video


def plan_video(meta: VideoMetadata, budget: int) -> VideoSampling | None:
    """One token per 28x28 cell per pair of frames. Final counts come from /tokenize."""
    if meta.duration_ms <= 0 or not math.isfinite(meta.fps) or meta.fps <= 0:
        raise VideoProbeError("sampling requires a known duration and frame rate")
    if budget < 8:
        raise VideoValidationError("insufficient visual token budget")
    width, height = meta.width, meta.height
    # Qwen samples up to two frames/s. Be conservative near the passthrough boundary.
    seconds = meta.duration_ms / 1000
    pairs = max(2, math.ceil(seconds * min(meta.fps, 2) / 2))
    native = max(4, math.ceil(width / 28) * math.ceil(height / 28))
    if native * pairs <= budget and seconds <= 60:
        return None

    # For long 16:9 HD clips, target a 16 x 9 grid. Short clips can keep more detail.
    cells = min(native, max(144, budget // pairs), budget // 2, 768)
    aspect = min(8.0, max(0.125, width / height))
    cols = max(2, round(math.sqrt(cells * aspect)))
    rows = max(2, round(math.sqrt(cells / aspect)))
    while cols * rows > budget // 2:
        if cols > rows:
            cols -= 1
        else:
            rows -= 1
    pairs = min(pairs, 384, budget // (cols * rows))
    return VideoSampling(
        frames=pairs * 2, width=cols * 28, height=rows * 28,
        estimated_video_tokens=pairs * cols * rows, visual_budget=budget,
    )


class VideoSampler:
    def __init__(self, budget: int):
        if budget < 8:
            raise ValueError("visual token budget must allow at least four frames")
        self.budget = budget
        self.slot = asyncio.Semaphore(1)

    def path_for(self, source: Path, budget: int | None = None) -> Path:
        return source.parent / "sampled" / f"{source.stem}-{budget or self.budget}.mp4"

    async def prepare(
        self, source: Path, metadata: VideoMetadata | None = None, *, budget: int | None = None
    ) -> tuple[Path, VideoSampling | None]:
        """Keep originals immutable and publish only fully validated inference copies."""
        target = self.path_for(source, budget)
        if target.is_file():
            return target, None
        meta = metadata or await asyncio.to_thread(probe_video, source)
        plan = plan_video(meta, budget if budget is not None else self.budget)
        if plan is None:
            return source, None
        start = time.perf_counter()
        async with self.slot:
            if target.is_file():
                return target, None
            target.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent) as staging:
                tmp = Path(staging) / "sample.mp4"
                await self.encode(source, tmp, meta.duration_ms, plan)
                sample = await asyncio.to_thread(probe_video, tmp)
                if (sample.width, sample.height, sample.frame_count) != (
                    plan.width, plan.height, plan.frames
                ) or abs(sample.duration_ms - meta.duration_ms) > 100:
                    raise VideoProbeError("incomplete sample or unexpected sample duration")
                os.replace(tmp, target)
        plan.processing_ms = round((time.perf_counter() - start) * 1000, 2)
        return target, plan

    @staticmethod
    async def encode(
        source: Path, target: Path, duration_ms: int, plan: VideoSampling,
        *, start_ms: int | None = None,
    ) -> None:
        w, h = plan.width, plan.height
        # Sample in presentation time, before scaling. Preserve the original clock.
        filters = (
            f"setpts=PTS-STARTPTS,fps={plan.frames * 1000}/{duration_ms}:round=up,"
            f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
        )
        seek = [] if start_ms is None else [
            "-ss", f"{start_ms / 1000:.3f}", "-t", f"{duration_ms / 1000:.3f}"
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-loglevel", "error", "-xerror",
                "-protocol_whitelist", "file", "-threads", "4", "-filter_threads", "2",
                *seek, "-i", str(source), "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", filters, "-frames:v", str(plan.frames),
                "-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
                "-crf", "18", "-pix_fmt", "yuv420p", "-map_metadata", "-1",
                str(target), stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            raise VideoProbeError("cannot start ffmpeg for adaptive sampling") from exc
        try:
            if await asyncio.wait_for(proc.wait(), timeout=180):
                raise VideoProbeError("ffmpeg could not sample this video")
        except asyncio.TimeoutError as exc:
            raise VideoProbeError("adaptive sampling timed out") from exc
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
