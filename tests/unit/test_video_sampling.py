import asyncio
import shutil
import subprocess

import pytest

from videoqa.errors import VideoProbeError
from videoqa.video.probe import VideoMetadata, probe_video
from videoqa.video.sampling import VideoSampler, plan_video


def video(w=1920, h=1080, ms=600_000):
    return VideoMetadata(ms, w, h, 30.0, "h264")


@pytest.mark.parametrize("w,h", [(1920, 1080), (1280, 720), (1080, 1920), (640, 480)])
@pytest.mark.parametrize("budget", [256, 3840, 6912])
def test_budget_grid(w, h, budget):
    plan = plan_video(video(w, h), budget)
    assert plan.width % 28 == plan.height % 28 == plan.frames % 2 == 0
    assert plan.estimated_video_tokens == (plan.width // 28) * (plan.height // 28) * (plan.frames // 2)
    assert 0 < plan.estimated_video_tokens <= budget
    assert (plan.width > plan.height) == (w > h)


def test_short_and_long_inputs():
    assert plan_video(video(320, 240, 2000), 6912) is None
    with pytest.raises(VideoProbeError):
        plan_video(video(ms=0), 6912)
    short = plan_video(video(ms=12000), 6912)
    long = plan_video(video(), 6912)
    assert short.width > long.width and short.frames < long.frames
    assert (long.width, long.height, long.frames) == (448, 252, 96)
    assert long.estimated_video_tokens == 6912


def test_interrupted_sampling_is_not_published(tmp_path, monkeypatch):
    sampler = VideoSampler(6912)
    original = tmp_path / "vid_a.mp4"
    original.write_bytes(b"original")

    async def interrupt(source, target, duration, plan):
        target.write_bytes(b"partial")
        raise asyncio.CancelledError()

    monkeypatch.setattr(sampler, "encode", interrupt)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(sampler.prepare(original, video()))
    assert original.read_bytes() == b"original"
    assert not list((tmp_path / "sampled").iterdir())


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires ffmpeg")
def test_real_ffmpeg_preserves_duration_and_reuses_sample(tmp_path):
    source = tmp_path / "vid_test.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=1280x720:r=25:d=5",
        "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", str(source),
    ], check=True)
    sampler = VideoSampler(512)
    target, plan = asyncio.run(sampler.prepare(source))
    assert plan and target != source
    result = probe_video(target)
    assert result.duration_ms == 5000 and result.frame_count == plan.frames
    assert result.width == plan.width and result.height == plan.height
    assert probe_video(source).width == 1280
    assert asyncio.run(sampler.prepare(source)) == (target, None)
