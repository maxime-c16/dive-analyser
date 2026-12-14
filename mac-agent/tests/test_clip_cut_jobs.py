"""Tests for Mac-agent clip-cut background worker and raw MP4 upload client."""
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src import clip_cut_jobs
from src.config import ServerConfig
from src.sync_client import SyncClient, SyncHTTPError


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg tools not installed")
async def test_spatial_audio_keeps_stereo_in_preview_and_cut(tmp_path):
    from src.clip_preview_jobs import render_preview

    fixture = tmp_path / "source.mov"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2",
         "-f", "lavfi", "-i", "sine=d=2", "-f", "lavfi", "-i", "sine=frequency=880:d=2",
         "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264",
         "-c:a", "aac", "-ac:a:0", "1", "-ac:a:1", "2", str(fixture)],
        check=True, timeout=20,
    )
    # Give the first sample description the iPhone's spatial audio tag.
    # ffmpeg then reports it as APAC or unknown depending on its version.
    original = fixture.read_bytes()
    assert original.count(b"mp4a") >= 2
    fixture.write_bytes(original.replace(b"mp4a", b"apac", 1))

    preview_dir = tmp_path / "preview"
    preview_dir.mkdir()
    preview = await render_preview(ffmpeg_path="ffmpeg", out_dir=preview_dir, job={
        "candidate_id": 1, "start_s": 0.0, "end_s": 1.0, "source_url": str(fixture),
    })
    cut = await clip_cut_jobs._cut_clip_async(
        ffmpeg_path="ffmpeg", ffprobe_path="ffprobe", source_url=str(fixture),
        start_s=0.0, end_s=1.0, out_dir=tmp_path, color_transfer="bt709",
    )
    for output in (preview, cut):
        track = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
             "stream=codec_name,channels", "-of", "csv=p=0", str(output)],
            text=True, timeout=10,
        )
        assert track.strip() == "aac,2"


def test_build_cut_ffmpeg_command_strips_metadata_handles_hdr_and_if_match(tmp_path):
    mp4 = tmp_path / "clip.mp4"
    sdr_cmd = clip_cut_jobs.build_cut_ffmpeg_command(
        ffmpeg_path="ffmpeg",
        source_url="https://b2.example/session.mov?X-Amz-Signature=secret",
        start_s=100.0,
        end_s=112.0,
        mp4_path=mp4,
        color_transfer="bt709",
        source_etag='"abc123etag"',
    )
    assert "-map_metadata" in sdr_cmd
    assert sdr_cmd[sdr_cmd.index("-map_metadata") + 1] == "-1"
    assert "-map_chapters" in sdr_cmd
    assert sdr_cmd[sdr_cmd.index("-map_chapters") + 1] == "-1"
    assert "-headers" in sdr_cmd
    assert sdr_cmd[sdr_cmd.index("-headers") + 1] == 'If-Match: "abc123etag"\r\n'
    vf_sdr = sdr_cmd[sdr_cmd.index("-vf") + 1]
    assert "zscale" not in vf_sdr
    assert sdr_cmd[sdr_cmd.index("-crf") + 1] == str(clip_cut_jobs.DEFAULT_CUT_CRF)
    assert sdr_cmd[sdr_cmd.index("-preset") + 1] == "veryfast"
    assert sdr_cmd[sdr_cmd.index("-maxrate") + 1] == f"{clip_cut_jobs.MAX_VIDEO_BITRATE_KBPS}k"
    assert sdr_cmd[sdr_cmd.index("-bufsize") + 1] == f"{clip_cut_jobs.MAX_VIDEO_BITRATE_KBPS * 2}k"

    hdr_cmd = clip_cut_jobs.build_cut_ffmpeg_command(
        ffmpeg_path="ffmpeg",
        source_url="https://b2.example/hdr.mov",
        start_s=10.0,
        end_s=22.0,
        mp4_path=mp4,
        color_transfer="arib-std-b67",
    )
    vf_hdr = hdr_cmd[hdr_cmd.index("-vf") + 1]
    assert "zscale=t=linear:npl=100" in vf_hdr
    assert "tonemap=tonemap=hable:desat=0" in vf_hdr
    assert "-color_trc" in hdr_cmd
    assert hdr_cmd[hdr_cmd.index("-color_trc") + 1] == "bt709"


def test_validate_cut_window_and_error_redaction():
    assert clip_cut_jobs.validate_cut_window(0.0, 10.0) == (0.0, 10.0)
    with pytest.raises(ValueError):
        clip_cut_jobs.validate_cut_window(float("nan"), 10.0)
    with pytest.raises(ValueError):
        clip_cut_jobs.validate_cut_window(10.0, 90.0)  # > 60s span
    with pytest.raises(ValueError):
        clip_cut_jobs.validate_cut_window(10.0, 10.2)  # < 0.5s span

    leaked = "Error opening https://b2.example/bucket/key.mov?X-Amz-Signature=TOPSECRET: 403 Forbidden"
    cleaned = clip_cut_jobs.sanitize_cut_error(leaked)
    assert "TOPSECRET" not in cleaned
    assert "https://" not in cleaned


@pytest.mark.asyncio
async def test_process_clip_cut_once_cuts_and_completes(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"fake-mp4-data")

    monkeypatch.setattr(
        clip_cut_jobs,
        "_cut_clip_async",
        AsyncMock(return_value=mp4),
    )

    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {
                    "candidate_id": 77,
                    "lease_token": "tok-12345678",
                    "cut_revision": 2,
                    "start_s": 100.0,
                    "end_s": 110.5,
                    "color_transfer": "bt709",
                    "source_etag": "etag-77",
                    "source_url": "https://b2.example/session.mov?sig=secret",
                }
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=AsyncMock(
            return_value={"candidate_id": 77, "extraction_status": "published", "dive_id": 999}
        ),
        fail_clip_cut=AsyncMock(),
    )

    config = SimpleNamespace(
        media=SimpleNamespace(
            temp_dir=str(tmp_path / "scratch"),
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
        )
    )

    processed = await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01")
    assert processed == 1
    sync_client.heartbeat_clip_cut.assert_awaited_once_with(77, "mac-media-01", "tok-12345678", 2)
    sync_client.complete_clip_cut.assert_awaited_once_with(
        candidate_id=77,
        agent_id="mac-media-01",
        lease_token="tok-12345678",
        cut_revision=2,
        mp4_path=str(mp4),
    )
    sync_client.fail_clip_cut.assert_not_called()


@pytest.mark.asyncio
async def test_process_clip_cut_once_reports_ffmpeg_b2_404_and_redacts_url(tmp_path, monkeypatch):
    secret_url = "https://b2.example/bucket/IMG.MOV?X-Amz-Credential=SECRETKEY"
    # Even when ffmpeg reports HTTP 404 from B2, fail_clip_cut MUST be called (never confused with dead lease!)
    monkeypatch.setattr(
        clip_cut_jobs,
        "_cut_clip_async",
        AsyncMock(side_effect=clip_cut_jobs._CutError(f"HTTP 404 Not Found reading {secret_url}")),
    )
    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {
                    "candidate_id": 88,
                    "lease_token": "tok-abcdef01",
                    "cut_revision": 1,
                    "start_s": 10.0,
                    "end_s": 20.0,
                    "source_url": secret_url,
                }
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=AsyncMock(),
        fail_clip_cut=AsyncMock(),
    )
    config = SimpleNamespace(
        media=SimpleNamespace(
            temp_dir=str(tmp_path / "scratch"),
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
        )
    )
    processed = await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01")
    assert processed == 0
    sync_client.fail_clip_cut.assert_awaited_once()
    reported_error = sync_client.fail_clip_cut.call_args.args[4]
    assert "SECRETKEY" not in reported_error
    assert "https://" not in reported_error


@pytest.mark.asyncio
async def test_422_leased_window_error_still_calls_fail_clip_cut(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"mp4-bytes")
    monkeypatch.setattr(clip_cut_jobs, "_cut_clip_async", AsyncMock(return_value=mp4))

    # A 422 message containing the word "leased" must NOT be misclassified as a dead lease!
    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {
                    "candidate_id": 95,
                    "lease_token": "tok-422msg",
                    "cut_revision": 1,
                    "start_s": 10.0,
                    "end_s": 20.0,
                    "source_url": "https://b2.example/session.mov",
                }
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=AsyncMock(
            side_effect=RuntimeError("clip cut complete failed: 422 duration does not match leased window")
        ),
        fail_clip_cut=AsyncMock(),
    )
    config = SimpleNamespace(
        media=SimpleNamespace(
            temp_dir=str(tmp_path / "scratch"),
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
        )
    )
    processed = await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01")
    assert processed == 0
    sync_client.fail_clip_cut.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_clip_cut_once_retries_transient_429_without_burning_attempt(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"mp4-bytes")
    monkeypatch.setattr(clip_cut_jobs, "_cut_clip_async", AsyncMock(return_value=mp4))
    monkeypatch.setattr(clip_cut_jobs, "UPLOAD_RETRY_BACKOFF_S", 0.01)

    complete_mock = AsyncMock(
        side_effect=[
            SyncHTTPError("clip cut complete failed: 429 Clip upload processor busy", status_code=429),
            {"candidate_id": 91, "extraction_status": "ready", "dive_id": None},
        ]
    )
    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {
                    "candidate_id": 91,
                    "lease_token": "tok-retry429",
                    "cut_revision": 1,
                    "start_s": 10.0,
                    "end_s": 20.0,
                    "source_url": "https://b2.example/session.mov",
                }
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=complete_mock,
        fail_clip_cut=AsyncMock(),
    )
    config = SimpleNamespace(
        media=SimpleNamespace(
            temp_dir=str(tmp_path / "scratch"),
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
        )
    )
    processed = await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01")
    assert processed == 1
    assert complete_mock.await_count == 2
    sync_client.fail_clip_cut.assert_not_called()


@pytest.mark.asyncio
async def test_sync_client_complete_clip_cut_streams_raw_mp4_with_stdin_headers(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"mp4-bytes")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["input"] = kwargs.get("input", "")
        return SimpleNamespace(stdout='{"candidate_id": 5, "extraction_status": "ready"}\n200', returncode=0)

    monkeypatch.setattr("src.sync_client.subprocess.run", fake_run)
    client = SyncClient(ServerConfig(url="https://dive.example", api_key="super-secret-worker-key"))
    res = await client.complete_clip_cut(
        candidate_id=5,
        agent_id="mac-media-01",
        lease_token="tok-12345678",
        cut_revision=3,
        mp4_path=str(mp4),
    )
    assert res["extraction_status"] == "ready"
    assert "super-secret-worker-key" not in " ".join(captured["cmd"])
    assert "-K" in captured["cmd"]
    assert "--data-binary" in captured["cmd"]
    assert f"@{mp4}" in captured["cmd"]
    assert 'header = "X-API-Key: super-secret-worker-key"' in captured["input"]
    assert 'header = "X-Media-Agent-Id: mac-media-01"' in captured["input"]
    assert 'header = "X-Lease-Token: tok-12345678"' in captured["input"]
    assert 'header = "X-Cut-Revision: 3"' in captured["input"]


@pytest.mark.asyncio
async def test_503_with_404_in_body_is_not_classified_as_dead_lease(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"mp4-bytes")
    monkeypatch.setattr(clip_cut_jobs, "_cut_clip_async", AsyncMock(return_value=mp4))
    monkeypatch.setattr(clip_cut_jobs, "UPLOAD_RETRY_BACKOFF_S", 0.01)

    # HTTP 503 whose body text mentions " 404 " MUST be treated as transient 503, NEVER dead lease!
    err_503_with_404_text = SyncHTTPError(
        "clip cut complete failed: 503 upstream 404 while staging", status_code=503
    )
    assert clip_cut_jobs._is_server_lease_dead(err_503_with_404_text) is False
    assert clip_cut_jobs._is_transient_upload_busy(err_503_with_404_text) is True

    # Structured 409 IS a dead lease and suppresses fail_clip_cut.
    err_409 = SyncHTTPError("clip cut complete failed: 409 superseded", status_code=409)
    assert clip_cut_jobs._is_server_lease_dead(err_409) is True

    complete_mock = AsyncMock(side_effect=err_503_with_404_text)
    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {
                    "candidate_id": 98,
                    "lease_token": "tok-503text",
                    "cut_revision": 1,
                    "start_s": 10.0,
                    "end_s": 20.0,
                    "source_url": "https://b2.example/session.mov",
                }
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=complete_mock,
        fail_clip_cut=AsyncMock(),
    )
    config = SimpleNamespace(
        media=SimpleNamespace(
            temp_dir=str(tmp_path / "scratch"),
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
        )
    )
    processed = await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01")
    assert processed == 0
    assert complete_mock.await_count == clip_cut_jobs.MAX_UPLOAD_RETRY_ATTEMPTS
    sync_client.fail_clip_cut.assert_awaited_once()

    # SyncClient itself raises SyncHTTPError with integer status_code.
    monkeypatch.setattr(
        "src.sync_client.subprocess.run",
        lambda *a, **k: SimpleNamespace(stdout='{"detail": "upstream 404"}\n503', returncode=0),
    )
    client = SyncClient(ServerConfig(url="https://dive.example", api_key="k"))
    with pytest.raises(SyncHTTPError) as exc_info:
        await client.complete_clip_cut(
            candidate_id=98,
            agent_id="mac-media-01",
            lease_token="tok-503text",
            cut_revision=1,
            mp4_path=str(mp4),
        )
    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_media_job_loop_interleaves_clip_cuts_under_continuous_media_load(monkeypatch):
    """Clip cut polling must not starve when normal media batches are continuously non-empty."""
    import asyncio
    import src.media_jobs as media_jobs

    stop = asyncio.Event()
    media_calls = 0
    clip_calls = 0

    async def fake_process_once():
        nonlocal media_calls
        media_calls += 1
        if media_calls >= media_jobs.CLIP_INTERLEAVE_EVERY_BATCHES * 2:
            stop.set()
        return 1

    async def fake_clip_once(cfg, client, agent_id, **_kwargs):
        nonlocal clip_calls
        clip_calls += 1
        return 1

    monkeypatch.setattr(
        media_jobs,
        "MediaJobProcessor",
        lambda *_: SimpleNamespace(process_once=fake_process_once, agent_id="mac-media-01"),
    )
    monkeypatch.setattr(clip_cut_jobs, "process_clip_cut_once", fake_clip_once)

    config = SimpleNamespace(
        media=SimpleNamespace(enabled=True, interval_seconds=60, max_jobs=1, leasing_enabled=True)
    )
    sync_client = SimpleNamespace(lease_clip_cuts=AsyncMock(return_value=[]))

    await asyncio.wait_for(media_jobs.run_media_job_loop(config, sync_client, stop), timeout=2)
    assert media_calls == media_jobs.CLIP_INTERLEAVE_EVERY_BATCHES * 2
    assert clip_calls >= 1


def test_build_cut_ffmpeg_command_bounds_bitrate_for_upload_limit(tmp_path):
    mp4 = tmp_path / "clip60.mp4"
    cmd = clip_cut_jobs.build_cut_ffmpeg_command(
        ffmpeg_path="ffmpeg",
        source_url="https://b2.example/4k60.mov",
        start_s=0.0,
        end_s=60.0,
        mp4_path=mp4,
        color_transfer="bt709",
    )
    assert "-maxrate" in cmd
    assert "-bufsize" in cmd
    maxrate_kbps = int(cmd[cmd.index("-maxrate") + 1].rstrip("k"))
    # 60s at maxrate + 128k audio must fit well under 250 MiB.
    estimated_bytes = (maxrate_kbps + clip_cut_jobs.AUDIO_BITRATE_KBPS) * 1000 * 60 / 8
    assert estimated_bytes < clip_cut_jobs.MAX_CLIP_UPLOAD_BYTES


@pytest.mark.asyncio
async def test_cut_clip_async_reencodes_oversized_output_and_rejects_unbounded_file(tmp_path, monkeypatch):
    monkeypatch.setattr(clip_cut_jobs, "_probe_clip_source", AsyncMock(return_value=("bt709", "0:1")))
    monkeypatch.setattr(clip_cut_jobs, "MAX_CLIP_UPLOAD_BYTES", 1024)
    monkeypatch.setattr(clip_cut_jobs, "TARGET_MAX_CLIP_BYTES", 900)
    monkeypatch.setattr(clip_cut_jobs, "FALLBACK_TARGET_CLIP_BYTES", 700)

    calls: list[list[str]] = []

    async def fake_run_fits(cmd, out_path, source_url):
        calls.append(cmd)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # First pass overshoots 1024 bytes; fallback 1080p fit pass succeeds at 512 bytes.
        out_path.write_bytes(b"x" * (2048 if len(calls) == 1 else 512))

    monkeypatch.setattr(clip_cut_jobs, "_run_ffmpeg_to_path", fake_run_fits)
    out = await clip_cut_jobs._cut_clip_async(
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        source_url="https://b2.example/4k.mov",
        start_s=10.0,
        end_s=70.0,
        out_dir=tmp_path / "fit-ok",
        color_transfer="bt709",
    )
    assert len(calls) == 2
    assert out.stat().st_size == 512
    assert "min(1920,iw)" in calls[1][calls[1].index("-vf") + 1]

    # If even the fallback pass stays over MAX_CLIP_UPLOAD_BYTES, _CutError is raised before upload.
    async def fake_run_still_huge(cmd, out_path, source_url):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"y" * 2048)

    monkeypatch.setattr(clip_cut_jobs, "_run_ffmpeg_to_path", fake_run_still_huge)
    with pytest.raises(clip_cut_jobs._CutError, match="upload limit"):
        await clip_cut_jobs._cut_clip_async(
            ffmpeg_path="ffmpeg",
            ffprobe_path="ffprobe",
            source_url="https://b2.example/4k.mov",
            start_s=10.0,
            end_s=70.0,
            out_dir=tmp_path / "fit-fail",
            color_transfer="bt709",
        )

    # process_clip_cut_once also refuses to upload an oversized cut file.
    oversized = tmp_path / "oversized.mp4"
    oversized.write_bytes(b"z" * 2048)
    monkeypatch.setattr(clip_cut_jobs, "_cut_clip_async", AsyncMock(return_value=oversized))
    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {
                    "candidate_id": 101,
                    "lease_token": "tok-oversize",
                    "cut_revision": 1,
                    "start_s": 0.0,
                    "end_s": 10.0,
                    "source_url": "https://b2.example/4k.mov",
                }
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=AsyncMock(),
        fail_clip_cut=AsyncMock(),
    )
    config = SimpleNamespace(
        media=SimpleNamespace(temp_dir=str(tmp_path / "s"), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    )
    processed = await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01")
    assert processed == 0
    sync_client.complete_clip_cut.assert_not_called()
    sync_client.fail_clip_cut.assert_awaited_once()


@pytest.mark.asyncio
async def test_persistent_storage_503_defers_lease_without_charging_attempt(tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"fake-mp4-data")
    monkeypatch.setattr(clip_cut_jobs, "_cut_clip_async", AsyncMock(return_value=mp4))
    monkeypatch.setattr(clip_cut_jobs, "UPLOAD_RETRY_BACKOFF_S", 0.0)
    busy = SyncHTTPError("clip cut complete failed: 503 Storage object reclamation in progress", status_code=503)
    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {"candidate_id": 91, "lease_token": "tok-91919191", "cut_revision": 1, "start_s": 10.0, "end_s": 20.0, "source_url": "https://b2.example/s.mov"}
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=AsyncMock(side_effect=busy),
        fail_clip_cut=AsyncMock(),
    )
    config = SimpleNamespace(media=SimpleNamespace(temp_dir=str(tmp_path / "scratch"), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe"))
    assert await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01") == 0
    assert sync_client.complete_clip_cut.await_count == clip_cut_jobs.MAX_UPLOAD_RETRY_ATTEMPTS
    sync_client.fail_clip_cut.assert_awaited_once()
    assert sync_client.fail_clip_cut.call_args.kwargs["defer"] is True


@pytest.mark.asyncio
async def test_cut_errors_are_not_deferred(tmp_path, monkeypatch):
    monkeypatch.setattr(clip_cut_jobs, "_cut_clip_async", AsyncMock(side_effect=clip_cut_jobs._CutError("ffmpeg exited 1")))
    sync_client = SimpleNamespace(
        lease_clip_cuts=AsyncMock(
            return_value=[
                {"candidate_id": 92, "lease_token": "tok-92929292", "cut_revision": 1, "start_s": 10.0, "end_s": 20.0, "source_url": "https://b2.example/s.mov"}
            ]
        ),
        heartbeat_clip_cut=AsyncMock(return_value={"status": "extracting"}),
        complete_clip_cut=AsyncMock(),
        fail_clip_cut=AsyncMock(),
    )
    config = SimpleNamespace(media=SimpleNamespace(temp_dir=str(tmp_path / "scratch"), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe"))
    await clip_cut_jobs.process_clip_cut_once(config, sync_client, "mac-media-01")
    assert sync_client.fail_clip_cut.call_args.kwargs["defer"] is False


@pytest.mark.asyncio
async def test_probe_reuses_only_successful_versioned_remote_streams(monkeypatch):
    from collections import OrderedDict

    cache = OrderedDict()
    monkeypatch.setattr(clip_cut_jobs, "_probe_cache", cache)
    read = AsyncMock(side_effect=[RuntimeError("offline"), ("bt709", "0:2"), (None, None),
                                  ("bt709", None), (None, "0:1"), (None, "0:1")])
    monkeypatch.setattr(clip_cut_jobs, "_read_clip_streams", read)
    probe = clip_cut_jobs._probe_clip_source
    url = "https://media.example/session.mov"
    with pytest.raises(RuntimeError):
        await probe("ffprobe", url, "abc")
    assert await probe("ffprobe", url + "?signature=private", "abc") == ("bt709", "0:2")
    assert await probe("ffprobe", url + "?signature=fresh", "abc") == ("bt709", "0:2")
    assert "private" not in repr(cache)
    assert await probe("ffprobe", url, "def") == (None, None)
    assert await probe("ffprobe", url + ".other", "def") == ("bt709", None)
    for _ in range(2):
        await probe("ffprobe", url, None)
    assert read.await_count == 6
