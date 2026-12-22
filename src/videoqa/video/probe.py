"""Read-only video metadata probing through ffprobe."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from videoqa.errors import VideoProbeError


@dataclass(frozen=True)
class VideoMetadata:
    duration_ms: int
    width: int
    height: int
    fps: float
    codec: str
    frame_count: int | None = None


def _parse_frame_rate(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        if "/" in value:
            numerator, denominator = value.split("/", 1)
            denominator_value = float(denominator)
            return float(numerator) / denominator_value if denominator_value else 0.0
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def probe_video(path: str | Path, ffprobe_bin: str | None = None) -> VideoMetadata:
    video_path = Path(path)
    executable = ffprobe_bin or shutil.which("ffprobe")
    if not executable:
        raise VideoProbeError("ffprobe is not available")
    if not video_path.is_file():
        raise VideoProbeError(f"video file does not exist: {video_path}")

    command = [
        executable, "-v", "error", "-protocol_whitelist", "file",
        "-show_streams", "-show_format",
        "-of", "json", str(video_path),
    ]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VideoProbeError(f"ffprobe failed: {type(exc).__name__}") from exc

    if completed.returncode != 0:
        detail = completed.stderr.strip().splitlines()[-1:] or ["unknown ffprobe error"]
        raise VideoProbeError(detail[0][:300])

    try:
        payload = json.loads(completed.stdout)
        streams = payload.get("streams", [])
        video_stream = next(
            stream for stream in streams if stream.get("codec_type") == "video"
        )
    except (ValueError, StopIteration, AttributeError, TypeError) as exc:
        raise VideoProbeError("no valid video stream found") from exc

    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    rotation = next(
        (side["rotation"] for side in video_stream.get("side_data_list", []) if "rotation" in side),
        video_stream.get("tags", {}).get("rotate", "0"),
    )
    if str(rotation).lstrip("-") in {"90", "270"}:
        width, height = height, width
    frames = str(video_stream.get("nb_frames", ""))
    fps = _parse_frame_rate(video_stream.get("r_frame_rate"))
    codec = str(video_stream.get("codec_name") or "unknown")

    format_duration = (payload.get("format") or {}).get("duration")
    stream_duration = video_stream.get("duration")
    try:
        duration_seconds = float(format_duration or stream_duration or 0.0)
    except (TypeError, ValueError):
        duration_seconds = 0.0

    if not math.isfinite(duration_seconds) or not math.isfinite(fps):
        raise VideoProbeError("ffprobe returned invalid duration or frame rate")
    if width <= 0 or height <= 0 or fps <= 0:
        raise VideoProbeError("ffprobe returned incomplete video dimensions or frame rate")

    return VideoMetadata(
        duration_ms=max(0, round(duration_seconds * 1000)),
        width=width,
        height=height,
        fps=round(fps, 6),
        codec=codec,
        frame_count=int(frames) if frames.isdigit() else None,
    )
