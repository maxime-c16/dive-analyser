"""Diver identity vectors: opt-in polling, lease -> window -> extractor -> report, cleanup."""
import asyncio
import hashlib
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from src import clip_identity_jobs as jobs
from src import diver_identity as di
from src.config import ServerConfig
from src.sync_client import SyncClient, SyncHTTPError

VECTOR = base64.b64encode(np.full(di.VECTOR_DIM, 1 / np.sqrt(di.VECTOR_DIM), "<f4").tobytes()).decode()
JOB = {"candidate_id": 41, "video_id": 3, "detection_s": 125.25, "duration_s": 600.0,
       "source_url": "https://b2.example/s.mov?X-Amz-Signature=secret", "source_etag": "etag-3", "lease": "lease-41"}


def _config(tmp_path):
    return SimpleNamespace(media=SimpleNamespace(temp_dir=str(tmp_path / "tmp"), ffmpeg_path="ffmpeg",
                                                 ffprobe_path="ffprobe"))


def _client(job=JOB, publish=None):
    return SimpleNamespace(next_clip_identity_jobs=AsyncMock(return_value=[job] if job else []),
                           publish_clip_identity=publish or AsyncMock(return_value=None))


@pytest.fixture
def assets(tmp_path):
    root = tmp_path / "diver-identity"
    root.mkdir()
    for name in jobs.ASSET_FILES:
        (root / name).write_bytes(b"onnx")
    return root


def test_assets_need_both_model_files(tmp_path, monkeypatch):
    root = tmp_path / "diver-identity"
    root.mkdir()
    (root / "person.onnx").write_bytes(b"x")
    assert jobs.identity_assets(root) is None
    (root / "clip_reid.onnx").write_bytes(b"x")
    monkeypatch.setattr(jobs.importlib.util, "find_spec", lambda name: object())
    assert jobs.identity_assets(root) == root
    monkeypatch.setattr(jobs.importlib.util, "find_spec", lambda name: None)
    assert jobs.identity_assets(root) is None  # no onnxruntime: stay idle


@pytest.mark.asyncio
async def test_without_assets_nothing_is_leased(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "identity_assets", lambda root=None: None)
    client = _client()
    assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1") == 0
    client.next_clip_identity_jobs.assert_not_awaited()


def test_window_bounds_follow_the_detector_time():
    assert jobs.window_bounds(125.25, 600.0) == (117.25, 10.5, 2.5)
    start, length, post = jobs.window_bounds(5.0, None)  # early dive: the cut starts at 0
    assert (start, length, post) == (0.0, 7.5, 2.5)
    start, length, post = jobs.window_bounds(599.0, 600.0)  # recording ends 1 s after the detector time
    assert (start, round(length, 3), round(post, 3)) == (591.0, 9.0, 1.0)
    with pytest.raises(ValueError):
        jobs.window_bounds(0.2, 0.5)


def test_window_command_is_a_niced_stream_copy_with_input_seek(tmp_path):
    cmd = jobs.build_window_command(ffmpeg_path="ffmpeg", source=JOB["source_url"], start_s=117.25, length_s=10.5,
                                    out_path=tmp_path / "w.mp4", source_etag="etag-3")
    assert cmd[:3] == ["nice", "-n", str(jobs.NICE)]
    assert cmd.index("-ss") < cmd.index("-i")  # input seek: only the window is read from B2
    assert cmd[cmd.index("-ss") + 1] == "117.250" and cmd[cmd.index("-t") + 1] == "10.500"
    assert cmd[cmd.index("-c") + 1] == "copy"
    assert cmd[cmd.index("-headers") + 1] == 'If-Match: "etag-3"\r\n'
    local = jobs.build_window_command(ffmpeg_path="ffmpeg", source="/tmp/s.mov", start_s=0, length_s=3,
                                      out_path=tmp_path / "w.mp4")
    assert "-headers" not in local


def _fake_tools(monkeypatch, found, seen):
    async def fake_run(cmd, timeout, cwd=None):
        if "src.diver_identity" in cmd:
            seen["extract"] = cmd
            assert Path(cmd[cmd.index("src.diver_identity") + 1]).is_file()
            return 0, (json.dumps(found) + "\n").encode(), b""
        seen.setdefault("cuts", []).append(cmd)
        Path(cmd[-1]).write_bytes(b"window")
        return 0, b"", b""

    monkeypatch.setattr(jobs, "_run", fake_run)


@pytest.mark.asyncio
async def test_lease_extract_and_report(tmp_path, monkeypatch, assets):
    seen = {}
    _fake_tools(monkeypatch, {"crops": 6, "doubt": True, "vector": VECTOR, "subject_conf": .71, "ambiguous": False},
                seen)
    client = _client()
    assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", None, assets) == 1
    client.next_clip_identity_jobs.assert_awaited_with(
        "mac-1", limit=1, model="clip-reid-b16-v1", assets=hashlib.sha256(b"onnxonnx").hexdigest())
    candidate, payload = client.publish_clip_identity.await_args.args
    assert candidate == 41
    assert payload == {"agent_id": "mac-1", "lease": "lease-41", "model": "clip-reid-b16-v1", "source_etag": "etag-3",
                       "detection_s": 125.25, "crops": 6, "doubt": True, "subject_conf": .71, "ambiguous": False,
                       "vector": VECTOR}
    assert np.isclose(np.linalg.norm(di.decode_vector(payload["vector"])), 1.0)
    cut = seen["cuts"][0]
    assert cut[cut.index("-i") + 1] == JOB["source_url"]
    extract = seen["extract"]
    assert extract[:3] == ["nice", "-n", str(jobs.NICE)]
    assert extract[extract.index("--post") + 1] == "2.500"
    assert extract[extract.index("--models") + 1] == str(assets)
    assert not (tmp_path / "tmp" / "clip-identity-41").exists()


@pytest.mark.asyncio
async def test_recording_fall_ends_are_passed_to_later_clips(tmp_path, monkeypatch, assets):
    seen = {}
    _fake_tools(monkeypatch, {"crops": 5, "doubt": False, "vector": VECTOR, "subject_conf": .9, "ambiguous": False,
                              "fall_end": -.233}, seen)
    client = _client()
    for _ in range(3):
        assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", None, assets) == 1
    # The extractor's own parser reads the list, negative values first included.
    extract = seen["extract"]
    parsed = di.arguments().parse_args(extract[extract.index("src.diver_identity") + 1:])
    assert parsed.earlier_ends == "-0.233,-0.233"
    assert json.loads((assets / jobs.FALL_ENDS_FILE).read_text()) == {"3": [-.233, -.233, -.233]}
    assert "fall_end" not in client.publish_clip_identity.await_args.args[1]  # the result contract is unchanged


@pytest.mark.asyncio
async def test_clip_without_enough_crops_is_still_reported(tmp_path, monkeypatch, assets):
    _fake_tools(monkeypatch, {"crops": 2, "doubt": False, "vector": VECTOR, "subject_conf": .2, "ambiguous": True}, {})
    client = _client()
    assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", None, assets) == 1
    payload = client.publish_clip_identity.await_args.args[1]
    assert (payload["crops"], payload["vector"], payload["ambiguous"]) == (2, None, True)


@pytest.mark.asyncio
async def test_stale_result_is_dropped_and_temp_files_removed(tmp_path, monkeypatch, assets):
    _fake_tools(monkeypatch, {"crops": 5, "doubt": False, "vector": VECTOR, "subject_conf": .9, "ambiguous": False}, {})
    client = _client(publish=AsyncMock(side_effect=SyncHTTPError("stale", status_code=409)))
    assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", None, assets) == 0
    assert not (tmp_path / "tmp" / "clip-identity-41").exists()
    client.publish_clip_identity = AsyncMock(side_effect=SyncHTTPError("busy", status_code=503))
    assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", None, assets) == 0


@pytest.mark.parametrize("codec", ["libx264", "libx265"])
def test_window_cut_runs_on_h264_and_hevc_sources(tmp_path, codec):
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed")
    source = tmp_path / "source.mp4"
    made = subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=108x192:rate=30:duration=4",
                           "-c:v", codec, "-g", "15", "-pix_fmt", "yuv420p", str(source)], capture_output=True)
    if made.returncode:
        pytest.skip(f"{codec} encoder unavailable")
    out = tmp_path / "window.mp4"
    cmd = jobs.build_window_command(ffmpeg_path=ffmpeg, source=str(source), start_s=1, length_s=2, out_path=out)
    assert subprocess.run(cmd, capture_output=True).returncode == 0
    assert out.stat().st_size > 0


@pytest.mark.asyncio
async def test_an_unreadable_source_reports_nothing(tmp_path, monkeypatch, assets):
    async def offline(cmd, timeout, cwd=None):
        return 1, b"", b"Connection refused"

    monkeypatch.setattr(jobs, "_run", offline)
    client = _client()
    for _ in range(5):
        assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", None, assets) == 0
    client.publish_clip_identity.assert_not_awaited()
    assert not list((tmp_path / "tmp").iterdir())


@pytest.mark.asyncio
async def test_a_crashing_extractor_reports_nothing(tmp_path, monkeypatch, assets):
    async def broken(cmd, timeout, cwd=None):
        Path(cmd[-1]).write_bytes(b"window") if "src.diver_identity" not in cmd else None
        return (139, b"", b"") if "src.diver_identity" in cmd else (0, b"", b"")

    monkeypatch.setattr(jobs, "_run", broken)
    client = _client()
    for _ in range(5):
        assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", None, assets) == 0
    client.publish_clip_identity.assert_not_awaited()
    assert not list((tmp_path / "tmp").iterdir())


@pytest.mark.asyncio
async def test_retained_original_is_cut_locally_then_url_on_failure(tmp_path, monkeypatch, assets):
    original = tmp_path / "session.mov"
    original.write_bytes(b"mov")
    previews = SimpleNamespace(lookup=lambda job: original, clear=lambda: setattr(previews, "cleared", True))
    seen = {}
    _fake_tools(monkeypatch, {"crops": 4, "doubt": False, "vector": VECTOR, "subject_conf": .8, "ambiguous": False},
                seen)
    client = _client()
    assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", previews, assets) == 1
    cut = seen["cuts"][0]
    assert cut[cut.index("-i") + 1] == str(original) and "-headers" not in cut

    calls = []

    async def local_fails(cmd, timeout, cwd=None):
        if "src.diver_identity" in cmd:
            return 0, json.dumps({"crops": 0, "doubt": False, "vector": None}).encode(), b""
        calls.append(cmd[cmd.index("-i") + 1])
        if cmd[cmd.index("-i") + 1] == str(original):
            return 1, b"", b"No such file"
        Path(cmd[-1]).write_bytes(b"window")
        return 0, b"", b""

    monkeypatch.setattr(jobs, "_run", local_fails)
    assert await jobs.process_clip_identity_once(_config(tmp_path), client, "mac-1", previews, assets) == 1
    assert calls == [str(original), JOB["source_url"]] and previews.cleared


@pytest.mark.asyncio
async def test_sync_client_identity_endpoints(monkeypatch):
    posts = []
    replies = iter([(200, json.dumps({"jobs": [JOB]})), (404, ""), (204, ""), (409, '{"detail": "stale"}')])

    def fake_post(url, data, api_key, timeout, ca_cert_path=""):
        posts.append((url, data))
        return next(replies)

    monkeypatch.setattr("src.sync_client._curl_post", fake_post)
    client = SyncClient(ServerConfig(url="https://s.local", api_key="k" * 48))
    assert await client.next_clip_identity_jobs("mac-1", limit=1, model="clip-reid-b16-v1", assets="ab12") == [JOB]
    assert posts[0] == ("https://s.local/api/v1/media/clip-identity/jobs",
                        {"agent_id": "mac-1", "limit": 1, "model": "clip-reid-b16-v1", "assets": "ab12"})
    assert await client.next_clip_identity_jobs("mac-1", model="clip-reid-b16-v1") == []  # older server
    await client.publish_clip_identity(41, {"lease": "lease-41"})
    assert posts[2][0] == "https://s.local/api/v1/media/clip-identity/41"
    with pytest.raises(SyncHTTPError) as raised:
        await client.publish_clip_identity(41, {"lease": "lease-41"})
    assert raised.value.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [True, False])
async def test_media_loop_alternates_identity_with_previews_only_with_assets(monkeypatch, installed):
    from src import clip_cut_jobs, clip_preview_jobs, media_jobs, session_detection_jobs

    stop = asyncio.Event()
    order = []

    async def fake_process_once():
        return 0

    async def fake_cut_once(cfg, client, agent_id, *, stats=None):
        order.append("cut")
        stats["leased"] = 0
        return 0

    async def fake_preview_once(cfg, client, agent_id, previews):
        order.append("preview")
        return 1  # previews still queued must not hold the vectors back

    async def fake_identity_once(cfg, client, agent_id, previews, assets):
        order.append("identity")
        return 0

    monkeypatch.setattr(media_jobs, "MediaJobProcessor",
                        lambda *_: SimpleNamespace(process_once=fake_process_once, agent_id="mac-1"))
    monkeypatch.setattr(clip_cut_jobs, "process_clip_cut_once", fake_cut_once)
    monkeypatch.setattr(session_detection_jobs, "detector_assets", lambda: None)
    monkeypatch.setattr(clip_preview_jobs, "process_clip_preview_once", fake_preview_once)
    monkeypatch.setattr(jobs, "process_clip_identity_once", fake_identity_once)
    monkeypatch.setattr(jobs, "identity_assets", lambda root=None: Path("/models") if installed else None)
    config = SimpleNamespace(media=SimpleNamespace(enabled=True, interval_seconds=0.02, max_jobs=1,
                                                   leasing_enabled=True, session_work=True))
    client = SimpleNamespace(lease_clip_cuts=AsyncMock(return_value=[]), next_clip_preview_jobs=AsyncMock(),
                             next_clip_identity_jobs=AsyncMock())
    asyncio.get_running_loop().call_later(0.15, stop.set)
    await asyncio.wait_for(media_jobs.run_media_job_loop(config, client, stop), timeout=2)
    if installed:
        assert order[:3] == ["cut", "preview", "identity"]
    else:
        assert "identity" not in order and "preview" in order


# --------------------------------------------------------------------------
# Production extractor and models, with stubbed ONNX sessions


def test_vector_encoding_round_trip_and_pooling():
    rng = np.random.default_rng(0)
    crops = rng.normal(size=(4, di.VECTOR_DIM)).astype(np.float32)
    crops /= np.linalg.norm(crops, axis=1, keepdims=True)
    vector = di.pooled(crops)
    assert vector.dtype == np.float32 and np.isclose(np.linalg.norm(vector), 1.0)
    mean = crops.mean(0)
    assert np.allclose(vector, mean / np.linalg.norm(mean), atol=1e-6)
    assert np.array_equal(di.decode_vector(di.encode_vector(vector)), vector)
    assert di.encode_vector(None) is None


def test_detector_keeps_boxes_whose_best_class_is_a_person():
    pred = np.zeros((4, 84), np.float32)
    pred[:, :4] = [[100, 100, 40, 120], [102, 101, 40, 120], [300, 300, 40, 120], [500, 500, 40, 120]]
    pred[0, 4], pred[1, 4], pred[2, 4] = .9, .8, .5  # two overlapping persons, one more person
    pred[2, 4 + 5] = .7  # ...whose best class is not a person
    pred[3, 4] = .1  # below the threshold
    boxes = di.PersonDetector._boxes(pred, 1.0, 0, 0, (640, 640, 3))
    assert len(boxes) == 1 and np.allclose(boxes[0], [80, 40, 120, 160, .9])


def test_clip_reid_prepares_flip_views_and_normalises():
    class FakeRunner:
        def run(self, blob):
            assert blob.shape == (4, 3, 256, 128) and blob.dtype == np.float32
            assert np.array_equal(blob[2:], blob[:2, :, :, ::-1])  # mirrored views follow the originals
            return np.tile(np.eye(1, di.VECTOR_DIM, dtype=np.float32), (4, 1)) * 3

    embedder = di.ClipReID.__new__(di.ClipReID)
    embedder.runner, embedder.batch = FakeRunner(), 8
    crops = [np.zeros((300, 100, 3), np.uint8), np.full((80, 30, 3), 200, np.uint8)]
    out = embedder.embed(crops)
    assert out.shape == (2, di.VECTOR_DIM) and np.allclose(np.linalg.norm(out, axis=1), 1.0)


def test_identify_reports_no_vector_below_three_crops(monkeypatch):
    models = SimpleNamespace(detector=None, embedder=SimpleNamespace(
        embed=lambda crops: np.tile(np.eye(1, di.VECTOR_DIM, dtype=np.float32), (len(crops), 1))))
    found = {"n": 2, "crops": [np.zeros((10, 5, 3), np.uint8)] * 2, "loose_scale": True, "ambiguous": False,
             "subject_conf": .3, "why": "few_upright"}
    offsets = []
    monkeypatch.setattr(di, "survey_end", lambda *a, **k: .12)
    monkeypatch.setattr(di, "extract", lambda *a, **k: offsets.append(k["offset"]) or found)
    result = di.identify(Path("w.mp4"), models, earlier_ends=[.2, .21, .19])
    assert offsets == [di.FALL_OFFSET_S] and result["fall_end"] == .12  # three earlier clips: still the default
    assert result["vector"] is None and result["crops"] == 2 and result["doubt"] is True
    monkeypatch.setattr(di, "extract", lambda *a, **k: offsets.append(k["offset"]) or {**found, "n": 3,
                                                                                         "crops": found["crops"] * 2})
    result = di.identify(Path("w.mp4"), models, earlier_ends=[.2, .21, .19, .2])
    assert result["crops"] == 3 and result["vector"].shape == (di.VECTOR_DIM,)
    assert offsets[-1] == .2


def test_recording_offset_is_the_densest_half_second():
    assert di.recording_offset([]) == di.FALL_OFFSET_S
    assert di.recording_offset([.1, None, .1, .1]) == di.FALL_OFFSET_S  # unknown ends do not count
    assert di.recording_offset([-.3, -.25, -.2, 1.4, -2.0, -.3]) == -.275
    assert di.recording_offset([5.0] * 50 + [.1] * 40) == .1  # only the latest 40 ends


def test_extract_skips_unexpected_frame_size(monkeypatch):
    monkeypatch.setattr(di, "display_size", lambda path, ffprobe="ffprobe": (1920, 1080))
    found = di.extract(Path("w.mp4"), detector=None)
    assert found["n"] == 0 and found["why"] == "unsupported_size" and found["crops"] == []


def test_an_empty_reply_keeps_its_status(monkeypatch):
    from types import SimpleNamespace

    from src import sync_client

    monkeypatch.setattr(sync_client.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="\n204", stderr="", returncode=0))
    assert sync_client._curl_post("https://example.invalid/x", {}, "key", 5) == (204, "")
