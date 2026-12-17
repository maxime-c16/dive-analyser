"""Tests for the Mac-agent review-preview worker."""
import asyncio
import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src import clip_preview_jobs
from src.config import ServerConfig
from src.sync_client import SyncClient, SyncHTTPError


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
    job = {"candidate_id": 7, "start_s": 14.1, "end_s": 28.1, "source_url": "https://b2/x", "lease": "tok-7"}
    client = SimpleNamespace(
        next_clip_preview_jobs=AsyncMock(return_value=[job]),
        upload_clip_preview=AsyncMock(return_value=None),
    )
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 1
    # The server hands re-renders of older previews only to agents declaring the current rendition.
    client.next_clip_preview_jobs.assert_awaited_with("mac-1", limit=4, preview_version=3)
    kwargs = client.upload_clip_preview.await_args.kwargs
    assert (kwargs["candidate_id"], kwargs["start_s"], kwargs["end_s"]) == (7, 14.1, 28.1)
    assert kwargs["lease"] == "tok-7"  # only this render's lease may be released
    assert not (tmp_path / "tmp" / "clip-preview-7").exists()

    client.upload_clip_preview = AsyncMock(side_effect=SyncHTTPError("stale", status_code=409))
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 0

    client.next_clip_preview_jobs = AsyncMock(return_value=[])
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac-1") == 0


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("size,expected,fps", [
    ("1920x1080", (960, 540), 30), ("1080x1920", (540, 960), 60), ("1280x720", (960, 540), 120),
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
    assert (probe["codec_name"], probe["width"], probe["height"], probe["r_frame_rate"]) == ("h264", *expected, f"{min(fps, 60)}/1")
    keyframes = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
         "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)],
        capture_output=True, check=True, text=True,
    ).stdout.split()
    assert len(keyframes) >= 2  # 2 s at one keyframe per second


@pytest.mark.asyncio
@pytest.mark.parametrize("leased,cuts_done,expected_poll", [(0, 0, 1), (1, 0, 3), (1, 1, 3)])
async def test_media_loop_gives_cuts_priority_without_starving_previews(monkeypatch, leased, cuts_done, expected_poll):
    from src import clip_cut_jobs, media_jobs, session_detection_jobs

    stop = asyncio.Event()
    calls = []

    async def cut(cfg, client, agent_id, *, stats):
        calls.append("cut")
        stats["leased"] = leased
        return cuts_done

    async def preview(*args):
        calls.append("preview")
        stop.set()
        return 0

    processor = SimpleNamespace(process_once=AsyncMock(return_value=0), agent_id="mac")
    monkeypatch.setattr(media_jobs, "MediaJobProcessor", lambda *_: processor)
    monkeypatch.setattr(clip_cut_jobs, "process_clip_cut_once", cut)
    monkeypatch.setattr(clip_preview_jobs, "process_clip_preview_once", preview)
    monkeypatch.setattr(session_detection_jobs, "detector_assets", lambda: None)
    config = SimpleNamespace(media=SimpleNamespace(enabled=True, interval_seconds=0.01, max_jobs=1))
    client = SimpleNamespace(lease_clip_cuts=AsyncMock(), next_clip_preview_jobs=AsyncMock())
    await asyncio.wait_for(media_jobs.run_media_job_loop(config, client, stop), timeout=2)
    assert calls == ["cut"] * expected_poll + ["preview"]


@pytest.mark.asyncio
async def test_detection_wakes_five_minute_idle_loop_before_next_source_lease(monkeypatch):
    from src import clip_cut_jobs, media_jobs, session_detection_jobs

    stop = asyncio.Event()
    calls = []

    async def detect(*args):
        calls.append("lease")
        return asyncio.create_task(asyncio.sleep(0.01))

    async def preview(*args):
        calls.append("preview")
        if len(calls) >= 3:
            stop.set()
        return 0

    processor = SimpleNamespace(process_once=AsyncMock(return_value=0), agent_id="mac")
    monkeypatch.setattr(media_jobs, "MediaJobProcessor", lambda *_: processor)
    monkeypatch.setattr(clip_cut_jobs, "process_clip_cut_once", AsyncMock(return_value=0))
    monkeypatch.setattr(clip_preview_jobs, "process_clip_preview_once", preview)
    monkeypatch.setattr(session_detection_jobs, "detector_assets", lambda: object())
    monkeypatch.setattr(session_detection_jobs, "poll_session_detection", detect)
    config = SimpleNamespace(media=SimpleNamespace(enabled=True, interval_seconds=300, max_jobs=1))
    client = SimpleNamespace(lease_clip_cuts=AsyncMock(), next_clip_preview_jobs=AsyncMock())
    await asyncio.wait_for(media_jobs.run_media_job_loop(config, client, stop), timeout=1)
    assert calls == ["preview", "lease", "preview"]


@pytest.mark.asyncio
async def test_preview_batch_bounds_parallelism_and_isolates_failures(tmp_path, monkeypatch):
    active = peak = 0

    async def render(*, job, out_dir, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        if job["candidate_id"] == 2:
            raise RuntimeError("failed render")
        path = out_dir / "preview.mp4"
        path.write_bytes(b"mp4")
        return path

    monkeypatch.setattr(clip_preview_jobs, "render_preview", render)
    jobs = [dict(candidate_id=i, start_s=0, end_s=5, source_url="https://example.test/x", lease=str(i))
            for i in range(4)]
    client = SimpleNamespace(next_clip_preview_jobs=AsyncMock(return_value=jobs), upload_clip_preview=AsyncMock())
    assert await clip_preview_jobs.process_clip_preview_once(_config(tmp_path), client, "mac") == 3
    assert peak == 2
    assert {(c.kwargs["candidate_id"], c.kwargs["lease"]) for c in client.upload_clip_preview.await_args_list} == {
        (0, "0"), (1, "1"), (3, "3"),
    }
    assert not list((tmp_path / "tmp").iterdir())


@pytest.mark.asyncio
async def test_detection_download_feeds_preview_and_falls_back_on_expiry(tmp_path, monkeypatch):
    from src import session_detection_jobs as detection
    from src.session_source import PreviewSource

    previews = PreviewSource()
    cfg = _config(tmp_path)
    cfg.agent = SimpleNamespace(id="mac")
    cfg.media.source_vault = SimpleNamespace(internal_stop_free_bytes=0)
    (tmp_path / "tmp").mkdir()
    url = "https://store.example/movie"
    lease = {"video_id": 1, "source_url": url, "etag": "v1", "size_bytes": 3, "lease_token": "lease"}
    job = {"source_url": url + "?new", "source_etag": "v1", "candidate_id": 4, "start_s": 1, "end_s": 7}
    client = SimpleNamespace(
        session_detection_request=AsyncMock(return_value={}),
        next_clip_preview_jobs=AsyncMock(return_value=[job]),
        upload_clip_preview=AsyncMock(),
    )

    async def download(job, work):
        path = work / "session.mov"
        path.write_bytes(b"mov")
        return path

    monkeypatch.setattr(detection, "download_session_source", download)
    monkeypatch.setattr(detection, "_scan", AsyncMock(return_value={"events": [[5, 1]], "camera": "test"}))
    await detection.run_session_detection(cfg, client, tmp_path, lease, previews)
    local = previews.lookup(job)
    assert local.read_bytes() == b"mov"
    seen = []

    async def render(*, job, out_dir, **kwargs):
        seen.append((job["source_url"], job["source_etag"]))
        if len(seen) == 2:
            raise RuntimeError("local source expired")
        path = out_dir / "preview.mp4"
        path.write_bytes(b"mp4")
        return path

    monkeypatch.setattr(clip_preview_jobs, "render_preview", render)
    for _ in range(2):
        assert await clip_preview_jobs.process_clip_preview_once(cfg, client, "mac", previews) == 1
    assert seen == [(str(local), None), (str(local), None), (url + "?new", "v1")]
    assert not local.exists()
    assert client.upload_clip_preview.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("transfer", ["smpte2084", "arib-std-b67"])
async def test_hdr_preview_tone_maps_pixels_after_downscaling(tmp_path, transfer):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe required")
    if b"zscale" not in subprocess.check_output(["ffmpeg", "-hide_banner", "-filters"], stderr=subprocess.DEVNULL):
        pytest.skip("zscale required")
    source = tmp_path / "hdr.mov"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=1080x1920:r=30:d=1",
        "-vf", f"format=yuv420p10le,setparams=color_primaries=bt2020:color_trc={transfer}:colorspace=bt2020nc",
        "-c:v", "libx265", "-preset", "ultrafast",
        "-x265-params", "pools=1:frame-threads=1:log-level=error", "-tag:v", "hvc1",
        "-color_primaries", "bt2020", "-color_trc", transfer, "-colorspace", "bt2020nc", str(source),
    ], check=True, timeout=30)
    path = await clip_preview_jobs.render_preview(
        ffmpeg_path="ffmpeg", out_dir=tmp_path,
        job={"candidate_id": 1, "source_url": str(source), "start_s": 0, "end_s": 1},
    )
    stream = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path),
    ]))["streams"][0]
    assert (stream["width"], stream["height"]) == (540, 960)
    assert stream["color_transfer"] == stream["color_space"] == stream["color_primaries"] == "bt709"

    def luma(file):
        pixels = subprocess.check_output([
            "ffmpeg", "-v", "error", "-i", str(file), "-vf", "scale=16:16", "-frames:v", "1",
            "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ])
        return sum(pixels) / len(pixels)

    assert abs(luma(path) - luma(source)) > 5


@pytest.mark.asyncio
async def test_preview_upload_sends_its_lease_in_a_header_not_the_url(tmp_path, monkeypatch):
    mp4 = tmp_path / "preview.mp4"
    mp4.write_bytes(b"mp4-bytes")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["input"] = kwargs.get("input", "")
        return SimpleNamespace(stdout="\n204", returncode=0)

    monkeypatch.setattr("src.sync_client.subprocess.run", fake_run)
    client = SyncClient(ServerConfig(url="https://dive.example", api_key="k"))
    await client.upload_clip_preview(
        candidate_id=7, agent_id="mac-media-01", start_s=1.0, end_s=2.0, mp4_path=str(mp4), lease="tok-7"
    )
    assert 'header = "X-Preview-Lease: tok-7"' in captured["input"]
    assert "tok-7" not in " ".join(captured["cmd"])  # URLs land in access logs
