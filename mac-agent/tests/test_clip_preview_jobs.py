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
    return SimpleNamespace(media=SimpleNamespace(temp_dir=str(tmp_path / "tmp"), ffmpeg_path=ffmpeg, ffprobe_path="ffprobe"))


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
    assert cmd[cmd.index("-force_key_frames") + 1] == "expr:gte(t,n_forced*1)"
    assert cmd[cmd.index("-maxrate") + 1] == "1200k"
    assert cmd[cmd.index("-map_metadata") + 1] == "-1"
    assert "+faststart" in cmd
    software = clip_preview_jobs.build_preview_ffmpeg_command(
        ffmpeg_path="ffmpeg", source_url="x", start_s=0, end_s=2, out_path=tmp_path / "p.mp4", hwaccel=False
    )
    assert "-hwaccel" not in software


@pytest.mark.asyncio
async def test_process_once_uploads_and_tolerates_stale_window(tmp_path, monkeypatch):
    async def fake_render(*, ffmpeg_path, ffprobe_path, job, out_dir):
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
    # The server hands re-renders of older previews only to agents declaring the current rendition.
    client.next_clip_preview_jobs.assert_awaited_with("mac-1", limit=1, preview_version=3)
    kwargs = client.upload_clip_preview.await_args.kwargs
    assert (kwargs["candidate_id"], kwargs["start_s"], kwargs["end_s"]) == (7, 14.1, 28.1)
    assert not (tmp_path / "tmp" / "clip-preview-7").exists()

    client.upload_clip_preview = AsyncMock(side_effect=SyncHTTPError("stale", status_code=409))
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 0

    client.next_clip_preview_jobs = AsyncMock(return_value=[])
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 0


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("size,expected,fps", [
    ("1920x1080", (960, 540), 30), ("1080x1920", (540, 960), 60),
])
async def test_render_preview_real_ffmpeg_preserves_cadence_and_adds_keyframes(tmp_path, size, expected, fps):
    source = tmp_path / "source.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={fps}:d=4",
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
    assert (probe["codec_name"], probe["width"], probe["height"], probe["r_frame_rate"]) == ("h264", *expected, f"{fps}/1")
    keyframes = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
         "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)],
        capture_output=True, check=True, text=True,
    ).stdout.split()
    assert len(keyframes) >= 2  # 2 s at one keyframe per second


@pytest.mark.asyncio
@pytest.mark.parametrize("leased,cuts_done,expect_preview", [(0, 0, True), (1, 0, False), (1, 1, False)])
async def test_media_loop_renders_previews_only_when_cut_queue_is_empty(monkeypatch, leased, cuts_done, expect_preview):
    import asyncio
    from src import clip_cut_jobs, media_jobs

    stop = asyncio.Event()
    preview_calls = 0

    async def fake_process_once():
        return 0

    async def fake_cut_once(cfg, client, agent_id, *, stats=None):
        stats["leased"] = leased
        return cuts_done

    async def fake_preview_once(cfg, client, agent_id):
        nonlocal preview_calls
        preview_calls += 1
        stop.set()
        return 0

    monkeypatch.setattr(
        media_jobs,
        "MediaJobProcessor",
        lambda *_: SimpleNamespace(process_once=fake_process_once, agent_id="mac-media-01"),
    )
    monkeypatch.setattr(clip_cut_jobs, "process_clip_cut_once", fake_cut_once)
    monkeypatch.setattr(clip_preview_jobs, "process_clip_preview_once", fake_preview_once)
    config = SimpleNamespace(
        media=SimpleNamespace(enabled=True, interval_seconds=0.05, max_jobs=1, leasing_enabled=True)
    )
    client = SimpleNamespace(lease_clip_cuts=AsyncMock(return_value=[]), next_clip_preview_jobs=AsyncMock())
    asyncio.get_running_loop().call_later(0.3, stop.set)
    await asyncio.wait_for(media_jobs.run_media_job_loop(config, client, stop), timeout=2)
    assert (preview_calls > 0) is expect_preview
