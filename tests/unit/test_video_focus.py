import asyncio
import shutil
import subprocess
from contextlib import ExitStack
from pathlib import Path

import pytest

from videoqa.errors import VideoProbeError
from videoqa.video.focus import extract_focus, parse_window, plan_focus
from videoqa.video.probe import VideoMetadata, probe_video
from videoqa.video.sampling import VideoSampler


def test_timestamp_ranges():
    for start, end in [(0, 3), (583, 589), (148, 154), (324, 329), (54, 58),
                       (514, 518), (242, 247), (438, 442), (550, 554), (570, 574)]:
        question = f"时间：{start//60:02}:{start%60:02}到{end//60:02}:{end%60:02}发生了什么？"
        assert parse_window(question, 600000) == (start * 1000, end * 1000)
    for question in ("02:28–02:34", "2分28秒至2分34秒", "00:02:28 - 00:02:34", "2：28 到 2：34"):
        assert parse_window(question, 600000) == (148000, 154000)
    assert parse_window("总结整段 10 分钟的视频", 600000) is None
    assert parse_window("在 00:00", 600000) == (0, 4000)
    assert parse_window("2分28秒", 600000) == (146000, 150000)
    assert parse_window("09:59", 600000) == (596000, 600000)
    assert parse_window("00:01", 1250) == (0, 1250)
    assert parse_window("09:59~10:00", 600000) == (599000, 600000)


@pytest.mark.parametrize("question", [
    "10:00", "09:59–10:01", "01:10到01:05", "00:60", "00:71:05", "02:15-02:15",
    "00:03和02:15", "01:02到02:03和04:06", "02:03到02:4", "02:3到02:04",
])
def test_invalid_range(question):
    with pytest.raises(VideoProbeError):
        parse_window(question, 600000)


def test_focus_grid():
    for w, h in [(1920, 1080), (720, 1280), (1920, 100), (100, 1920)]:
        meta = VideoMetadata(600000, w, h, 24, "h264")
        for budget in [288, 512, 1024, 2304]:
            for duration in [1000, 3000, 4000, 6000, 600000]:
                p = plan_focus(meta, duration, budget)
                assert p.width % 28 == p.height % 28 == p.frames % 2 == 0
                assert 4 <= p.frames <= 24
                assert 0 < p.estimated_video_tokens <= budget
                assert p.estimated_video_tokens == p.width * p.height * p.frames // (28 * 28 * 2)
    with pytest.raises(VideoProbeError):
        plan_focus(meta, 4000, 287)


@pytest.mark.parametrize("error", [asyncio.CancelledError, VideoProbeError])
def test_focus_cleanup_on_error(tmp_path, monkeypatch, error):
    source = tmp_path / "original.mp4"
    sampler = VideoSampler(4608)
    monkeypatch.setattr("videoqa.video.focus.probe_video",
                        lambda _: VideoMetadata(10000, 480, 270, 24, "h264"))

    async def interrupt(src, target, duration, plan, *, start_ms):
        target.write_bytes(b"partial")
        raise error()

    monkeypatch.setattr(sampler, "encode", interrupt)
    with pytest.raises(error), ExitStack() as cleanup:
        asyncio.run(extract_focus(source, "00:02", 2304, cleanup, sampler))
    assert not list((tmp_path / "sampled").iterdir())


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg")
def test_focus_reads_the_requested_second(tmp_path):
    source = tmp_path / "original.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x180:r=24:d=2",
        "-f", "lavfi", "-i", "color=blue:s=320x180:r=24:d=1", "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1:a=0", "-c:v", "libx264", "-threads", "2", str(source),
    ], check=True)
    with ExitStack() as cleanup:
        clip, info = asyncio.run(extract_focus(source, "00:02-00:03", 2304, cleanup, VideoSampler(4608)))
        assert (info.start_ms, info.end_ms, info.frames) == (2000, 3000, 4)
        assert probe_video(clip.path).duration_ms == 1000
        rgb = subprocess.check_output([
            "ffmpeg", "-v", "error", "-i", clip.path, "-frames:v", "1", "-vf", "scale=1:1",
            "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
        ])
        assert rgb[2] > 190 and rgb[0] < 50
    assert source.is_file() and not Path(clip.path).exists()
