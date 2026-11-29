"""Tests for the Mac-agent review-preview worker."""
import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src import clip_preview_jobs
from src.sync_client import SyncHTTPError


def _config(tmp_path, ffmpeg="ffmpeg"):
    return SimpleNamespace(media=SimpleNamespace(temp_dir=str(tmp_path / "tmp"), ffmpeg_path=ffmpeg))


def test_preview_command_is_small_seekable_and_metadata_free(tmp_path):
    cmd = clip_preview_jobs.build_preview_ffmpeg_command(
        ffmpeg_path="ffmpeg",
        source_url="https://b2.example/s.mov?X-Amz-Signature=secret",
        start_s=14.1,
        end_s=28.1,
        out_path=tmp_path / "p.mp4",
        source_etag="etag-1",
    )
    assert cmd[cmd.index("-ss") + 1] == "14.100"
    assert cmd[cmd.index("-t") + 1] == "14.000"
    assert cmd.index("-ss") < cmd.index("-i")  # input seek: only the slice is read from B2
    assert cmd[cmd.index("-headers") + 1] == 'If-Match: "etag-1"\r\n'
    assert cmd[cmd.index("-hwaccel") + 1] == "videotoolbox"
    assert cmd[cmd.index("-g") + 1] == "15" and cmd[cmd.index("-sc_threshold") + 1] == "0"
    assert cmd[cmd.index("-map_metadata") + 1] == "-1"
    assert "+faststart" in cmd
    software = clip_preview_jobs.build_preview_ffmpeg_command(
        ffmpeg_path="ffmpeg", source_url="x", start_s=0, end_s=2, out_path=tmp_path / "p.mp4", hwaccel=False
    )
    assert "-hwaccel" not in software


@pytest.mark.asyncio
async def test_process_once_uploads_and_tolerates_stale_window(tmp_path, monkeypatch):
    async def fake_render(*, ffmpeg_path, job, out_dir):
        path = out_dir / "preview.mp4"
        path.write_bytes(b"mp4")
        return path

    monkeypatch.setattr(clip_preview_jobs, "render_preview", fake_render)
    job = {"candidate_id": 7, "start_s": 14.1, "end_s": 28.1, "source_url": "https://b2/x"}
    client = SimpleNamespace(
        next_clip_preview_jobs=AsyncMock(return_value=[job]),
        upload_clip_preview=AsyncMock(return_value=None),
    )
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 1
    kwargs = client.upload_clip_preview.await_args.kwargs
    assert (kwargs["candidate_id"], kwargs["start_s"], kwargs["end_s"]) == (7, 14.1, 28.1)
    assert not (tmp_path / "tmp" / "clip-preview-7").exists()

    client.upload_clip_preview = AsyncMock(side_effect=SyncHTTPError("stale", status_code=409))
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 0

    client.next_clip_preview_jobs = AsyncMock(return_value=[])
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 0


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("size,expected", [("1920x1080", (1280, 720)), ("1080x1920", (720, 1280))])
async def test_render_preview_real_ffmpeg_720p_with_half_second_keyframes(tmp_path, size, expected):
    source = tmp_path / "source.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=60:d=4",
         "-c:v", "libx264", "-preset", "ultrafast", "-y", str(source)],
        check=True, timeout=60,
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    job = {"candidate_id": 1, "start_s": 1.0, "end_s": 3.0, "source_url": str(source)}
    path = await clip_preview_jobs.render_preview(ffmpeg_path="ffmpeg", job=job, out_dir=out_dir)
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,width,height,r_frame_rate", "-of", "json", str(path)],
        capture_output=True, check=True,
    ).stdout)["streams"][0]
    assert (probe["codec_name"], probe["width"], probe["height"], probe["r_frame_rate"]) == ("h264", *expected, "30/1")
    keyframes = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
         "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)],
        capture_output=True, check=True, text=True,
    ).stdout.split()
    assert len(keyframes) >= 4  # 2 s at one keyframe per 0.5 s
