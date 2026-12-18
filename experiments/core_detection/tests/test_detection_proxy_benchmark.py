"""Dedicated tests for the offline detection proxy benchmark.

Covers:
- Optimal one-to-one timestamp matching (Hungarian assignment, tolerance edges,
  signed/abs deltas, empty sets).
- Calibration span overlap calculation.
- Manifest loading, deterministic aliasing, and strict no-leakage guarantees.
- Proxy creation preserving audio, upright display orientation (including
  rotated portrait MOV inputs), and video/audio timing.
- Separation of creation, cold, cold-end-to-end, reuse, and calibration wall
  times, plus cache reuse (`--reuse-existing-proxies`).
- Integration with `benchmark_session_calibration.py` with sanitized output.
- Synthetic end-to-end smoke test exercising the unmodified `mac-agent`
  detector CLI (`python3 -m src.dive_detector`) on a rotated audiovisual
  synthetic video vs its generated detection proxy.

Run: python3 -m pytest experiments/core_detection/tests/test_detection_proxy_benchmark.py -q
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import wave

import cv2
import numpy as np
import pytest

HERE = Path(__file__).resolve().parent.parent
REPO_ROOT = HERE.parents[1]
MAC_AGENT_DIR = REPO_ROOT / "mac-agent"

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import benchmark_detection_proxy as bdp


HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# ---------------------------------------------------------------------------
# Helpers for synthetic media & assets
# ---------------------------------------------------------------------------

def _textured_background(width: int, height: int, seed: int = 11) -> np.ndarray:
    """Create a rich textured BGR background with stable SIFT structure."""
    rng = np.random.default_rng(seed)
    canvas = np.full((height, width, 3), 95, dtype=np.uint8)
    for _ in range(320):
        x = int(rng.integers(0, max(1, width - 24)))
        y = int(rng.integers(0, max(1, int(height * 0.72) - 24)))
        w = int(rng.integers(8, 34))
        h = int(rng.integers(8, 34))
        val = int(rng.integers(15, 245))
        cv2.rectangle(canvas, (x, y), (x + w, y + h), (val, val, val), -1)
    # Add an unmistakable asymmetric orientation marker in the top-left corner
    # (bright square) and bottom-right corner (dark square) so pixel-level
    # orientation can be verified directly.
    cv2.rectangle(canvas, (8, 8), (64, 64), (245, 245, 245), -1)
    cv2.rectangle(canvas, (width - 64, height - 64), (width - 8, height - 8), (15, 15, 15), -1)
    return cv2.GaussianBlur(canvas, (3, 3), 0)


def _create_rotated_portrait_mov(
    dest: Path,
    *,
    duration_s: float = 12.0,
    fps: int = 30,
    upright_w: int = 360,
    upright_h: int = 640,
    dive_time_s: float | None = 5.5,
    with_audio: bool = True,
) -> np.ndarray:
    """Create a portrait MOV encoded as landscape with display_rotation -90.

    Matches real iPhone portrait originals where coded pixels are landscape
    (640x360) and Display Matrix rotation -90 displays them upright (360x640).
    Returns the upright BGR background frame used to build the video.
    """
    bg = _textured_background(upright_w, upright_h, seed=11)
    tmp_dir = dest.parent / f".build_{dest.stem}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    raw_video = tmp_dir / "raw_video.mp4"
    raw_audio = tmp_dir / "raw_audio.wav"
    muxed = tmp_dir / "muxed.mp4"

    n_frames = int(round(duration_s * fps))
    coded_w, coded_h = upright_h, upright_w  # rotated 90° CCW before -90 display matrix

    # Pipe raw BGR frames directly into ffmpeg to produce a clean H.264 stream.
    enc_cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{coded_w}x{coded_h}", "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
        "-pix_fmt", "yuv420p",
        str(raw_video),
    ]
    proc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for idx in range(n_frames):
            t = idx / fps
            frame = bg.copy()
            if dive_time_s is not None and (dive_time_s - 0.35) <= t <= (dive_time_s + 0.35):
                # Synthesize a crisp downward crossing across champ-aug22 lanes
                # (320x320 coords: x=90..215, upper y=140 -> lower y=151).
                frac = (t - (dive_time_s - 0.35)) / 0.70
                y_320 = 128.0 + frac * 42.0  # sweeps cleanly from y=128 down to y=170
                y_px = int(round(y_320 * upright_h / 320.0))
                x1 = int(round(105 * upright_w / 320.0))
                x2 = int(round(195 * upright_w / 320.0))
                cv2.rectangle(
                    frame,
                    (x1, max(0, y_px - 10)),
                    (x2, min(upright_h - 1, y_px + 10)),
                    (250, 250, 250),
                    -1,
                )
            # Rotate 90° CCW so applying display_rotation=-90 (90° CW) restores upright.
            coded = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
            proc.stdin.write(coded.tobytes())
    finally:
        proc.stdin.close()
    stderr_out = proc.stderr.read() if proc.stderr else b""
    assert proc.wait() == 0, stderr_out.decode("utf-8", "replace")

    if with_audio:
        sr = 48000
        n_samples = int(round(duration_s * sr))
        rng = np.random.default_rng(42)
        # Quiet ambient floor + sharp broadband splash burst synchronized with dive_time_s.
        samples = rng.normal(0.0, 25.0, size=n_samples)
        if dive_time_s is not None:
            start_s = int(round((dive_time_s - 0.15) * sr))
            end_s = int(round((dive_time_s + 0.35) * sr))
            samples[max(0, start_s):min(n_samples, end_s)] += rng.normal(
                0.0, 9000.0, size=max(0, min(n_samples, end_s) - max(0, start_s))
            )
        pcm = np.clip(samples, -32767, 32767).astype("<i2")
        with wave.open(str(raw_audio), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(np.repeat(pcm[:, None], 2, axis=1).tobytes())
        subprocess.check_call([
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-i", str(raw_video), "-i", str(raw_audio),
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
            str(muxed),
        ])
    else:
        muxed = raw_video

    # Remux into .mov with real Display Matrix rotation -90.
    subprocess.check_call([
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-display_rotation:v:0", "-90",
        "-i", str(muxed),
        "-c", "copy",
        str(dest),
    ])
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return bg


def _create_synthetic_detector_assets(assets_dir: Path, upright_bg_bgr: np.ndarray) -> None:
    """Build synthetic camera_references.npz + crossing_model.npz for champ-aug22."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    gray_320 = cv2.resize(
        cv2.cvtColor(upright_bg_bgr, cv2.COLOR_BGR2GRAY),
        (320, 320),
        interpolation=cv2.INTER_AREA,
    )
    mask = np.full(gray_320.shape, 255, np.uint8)
    mask[240:] = 0
    sift = cv2.SIFT_create(
        nfeatures=750,
        nOctaveLayers=3,
        contrastThreshold=0.025,
        edgeThreshold=10,
        sigma=1.6,
        descriptorType=cv2.CV_8U,
    )
    kps, desc = sift.detectAndCompute(gray_320, mask)
    points = np.float32([p.pt for p in kps]).reshape(-1, 2)
    assert desc is not None and len(points) >= 40

    np.savez(
        assets_dir / "camera_references.npz",
        **{
            "champ-aug22:points": points,
            "champ-aug22:descriptors": desc,
        },
    )
    # Minimal 1-tree forest (5 nodes): requires BOTH elevated visual crossing
    # strength (feature 12 = window (-4, 1) col 0) AND elevated audio band energy
    # (feature 14 = window (-4, 1) col 2, 125-400 Hz) so audio is genuinely
    # exercised by the real unmodified detector.
    tree = np.array([
        [12.0, 1.5, 1.0, 2.0, 0.0],   # node 0: visual crossing > 1.5 ?
        [-1.0, 0.0, -1.0, -1.0, 0.0], # node 1: leaf -> 0.0
        [14.0, 0.5, 3.0, 4.0, 0.0],   # node 2: audio band > 0.5 ?
        [-1.0, 0.0, -1.0, -1.0, 0.0], # node 3: leaf -> 0.0
        [-1.0, 0.0, -1.0, -1.0, 0.9], # node 4: leaf -> 0.9 (> 0.35 threshold)
    ], dtype=np.float32)
    np.savez(assets_dir / "crossing_model.npz", tree_0=tree)


# ---------------------------------------------------------------------------
# Unit tests: 1-to-1 timestamp agreement & span overlap
# ---------------------------------------------------------------------------

def test_one_to_one_matching_maximizes_cardinality_then_minimizes_delta():
    # Classic greedy trap:
    # orig = [10.0, 10.6], proxy = [10.4, 11.4], tol = 1.0.
    # Greedy closest pair picks (10.6, 10.4) leaving 10.0 unable to match 11.4 (only 1 match).
    # Optimal 1-to-1 Hungarian picks (10.0, 10.4) and (10.6, 11.4) -> 2 matches!
    orig = [[10.0, 0.8], [10.6, 0.7]]
    proxy = [[10.4, 0.82], [11.4, 0.65]]
    pairs = bdp.match_timestamps_one_to_one(orig, proxy, tolerance_s=1.0)
    assert pairs == [(0, 0), (1, 1)]

    summary = bdp.summarize_timestamp_agreement(orig, proxy, tolerance_s=1.0)
    assert summary["matched_count"] == 2
    assert summary["recall_vs_original"] == 1.0
    assert summary["precision_vs_original"] == 1.0
    assert summary["f1_vs_original"] == 1.0
    assert summary["jaccard"] == 1.0
    assert summary["signed_delta_s"]["mean"] == pytest.approx(0.6)
    assert summary["abs_delta_s"]["max"] == pytest.approx(0.8)


def test_one_to_one_matching_enforces_tolerance_and_uniqueness():
    orig = [[10.0, 0.9], [30.0, 0.8]]
    proxy = [[10.2, 0.9], [10.4, 0.85], [31.5, 0.8]]
    # At tol=1.0: 10.0 matches closest (10.2), 10.4 stays proxy-only, 31.5 is outside 1.0 of 30.0.
    summary = bdp.summarize_timestamp_agreement(orig, proxy, tolerance_s=1.0)
    assert summary["matched_count"] == 1
    assert summary["original_only_count"] == 1
    assert summary["proxy_only_count"] == 2
    assert summary["abs_delta_s"]["max"] == pytest.approx(0.2)

    # Empty edge cases
    both_empty = bdp.summarize_timestamp_agreement([], [], tolerance_s=1.0)
    assert both_empty["matched_count"] == 0
    assert both_empty["f1_vs_original"] == 1.0
    assert both_empty["jaccard"] == 1.0
    assert both_empty["abs_delta_s"] is None


def test_span_overlap_fraction():
    orig_spans = [[0.0, 10.0, None], [10.0, 60.0, "cam-a"]]
    proxy_spans = [[0.0, 12.0, None], [12.0, 60.0, "cam-a"]]
    overlap = bdp.compute_span_overlap_fraction(
        orig_spans, proxy_spans, original_status="ok", proxy_status="ok"
    )
    assert overlap == pytest.approx(58.0 / 60.0, abs=1e-5)

    assert bdp.compute_span_overlap_fraction(
        [], [], original_status="unsupported", proxy_status="unsupported"
    ) == 1.0
    assert bdp.compute_span_overlap_fraction(
        orig_spans, [], original_status="ok", proxy_status="unsupported"
    ) == 0.0


# ---------------------------------------------------------------------------
# Unit tests: manifest loading, privacy, label scorer, and timing separation
# ---------------------------------------------------------------------------

def test_load_recordings_deterministic_aliasing_and_no_path_leak_on_error(tmp_path):
    v_b = tmp_path / "zeta_private.mov"
    v_a = tmp_path / "alpha_private.mov"
    v_a.write_bytes(b"a")
    v_b.write_bytes(b"b")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "rec_z": "zeta_private.mov",
        "rec_a": {"path": str(v_a)},
    }))
    specs = bdp.load_recordings([], manifest)
    assert [(s.recording_id, s.alias) for s in specs] == [
        ("rec_a", "recording_001"),
        ("rec_z", "recording_002"),
    ]

    bad_manifest = tmp_path / "bad.json"
    bad_manifest.write_text(json.dumps({"SECRET_ID_XYZ": str(tmp_path / "missing_secret_clip.mov")}))
    with pytest.raises(FileNotFoundError) as exc_info:
        bdp.load_recordings([], bad_manifest)
    assert "SECRET_ID_XYZ" not in str(exc_info.value)
    assert "missing_secret_clip" not in str(exc_info.value)


def test_benchmark_timing_separation_privacy_and_label_scorer(tmp_path, monkeypatch):
    # Use intentionally recognizable secret identifiers and paths to prove zero leakage.
    secret_dir = tmp_path / "private_vault_do_not_leak"
    secret_dir.mkdir()
    src_video = secret_dir / "alice_private_session_IMG_9999.mov"
    src_video.write_bytes(b"x" * 2048)

    secret_assets = tmp_path / "secret_assets_bundle_dir"
    secret_assets.mkdir()
    (secret_assets / "camera_references.npz").write_bytes(b"fake-ref")

    secret_labels = tmp_path / "secret_triage_labels.json"
    secret_labels.write_text(json.dumps({
        "SECRET_REC_98765": {
            "duration": 60.0,
            "etag": "etag-1",
            "labels": [
                {"t_s": 10.0, "triage_status": "kept", "source_etag": "etag-1"},
                {"t_s": 30.0, "triage_status": "kept", "source_etag": "etag-1"},
                {"t_s": 45.0, "triage_status": "rejected", "source_etag": "etag-1"},
            ],
        },
        "MISSING_SECRET_ID_4321": {
            "duration": 20.0,
            "labels": [{"t_s": 5.0, "triage_status": "kept"}],
        },
    }))

    call_order: list[str] = []

    def fake_probe(ffprobe, path):
        is_orig = path == src_video
        return bdp.MediaProbe(
            size_bytes=2048 if is_orig else 512,
            duration_s=60.0,
            video_codec="hevc" if is_orig else "h264",
            pix_fmt="yuv420p10le" if is_orig else "yuv420p",
            coded_width=1920 if is_orig else 320,
            coded_height=1080 if is_orig else 568,
            rotation_deg=270 if is_orig else 0,
            display_width=1080 if is_orig else 320,
            display_height=1920 if is_orig else 568,
            orientation="portrait",
            avg_fps=60.0 if is_orig else 15.0,
            video_duration_s=60.0,
            has_audio=True,
            audio_stream_ordinal=0,
            audio_codec="aac",
            audio_sample_rate=48000 if is_orig else 24000,
            audio_channels=2 if is_orig else 1,
            audio_duration_s=60.0,
        )

    def fake_create(ffmpeg, source, output, profile, *, has_audio, audio_stream_ordinal=0, seconds=None):
        call_order.append("proxy_create")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"p" * 512)
        return 1.25, "libx264"

    det_counts = {"orig": 0, "proxy": 0}

    def fake_run_detector(video, assets, **kwargs):
        is_orig = video == src_video
        tag = "orig" if is_orig else "proxy"
        det_counts[tag] += 1
        call_order.append(f"detect_{tag}_{det_counts[tag]}")
        wall = (4.0 if det_counts[tag] == 1 else 3.2) if is_orig else (0.9 if det_counts[tag] == 1 else 0.7)
        events = [[10.0, 0.9], [30.0, 0.85]] if is_orig else [[10.15, 0.88], [30.2, 0.82]]
        return bdp.DetectorRunResult(
            status="ok",
            returncode=0,
            wall_s=wall,
            camera="snmt-oct04",
            events=events,
            spans=[[0.0, 60.0, "snmt-oct04"]],
            occlusion_events=[[e[0], e[1], 0.0, 0.0, 0.0, 0.0] for e in events],
        )

    def fake_measure_cal(video, assets, **kwargs):
        is_orig = video == src_video
        call_order.append("cal_orig" if is_orig else "cal_proxy")
        return bdp.CalibrationResult(status="ok", wall_s=0.8 if is_orig else 0.2, span_count=1)

    monkeypatch.setattr(bdp, "probe_media", fake_probe)
    monkeypatch.setattr(bdp, "create_detection_proxy", fake_create)
    monkeypatch.setattr(bdp, "run_mac_detector_cli", fake_run_detector)
    monkeypatch.setattr(bdp, "measure_calibration_phase", fake_measure_cal)

    cache_dir = tmp_path / "secret_proxy_cache"
    scorer_dir = tmp_path / "secret_scorer_out"
    specs = [bdp.RecordingSpec("SECRET_REC_98765", "recording_001", src_video)]
    profile = bdp.BUILTIN_PROFILES["320p-15fps"]

    report = bdp.run_benchmark(
        specs,
        secret_assets,
        [profile],
        mac_agent_dir=MAC_AGENT_DIR,
        reuse_runs=2,
        labels_path=secret_labels,
        label_tolerance_s=1.0,
        proxy_cache_dir=cache_dir,
        scorer_artifacts_dir=scorer_dir,
    )

    # Original cold/reuse/calibration MUST run before proxy_create so original cold stays cold.
    assert call_order == [
        "detect_orig_1", "detect_orig_2", "detect_orig_3", "cal_orig",
        "proxy_create",
        "detect_proxy_1", "detect_proxy_2", "detect_proxy_3", "cal_proxy",
    ]

    prof_block = report["profiles"]["320p-15fps"]
    rec_row = prof_block["recordings"][0]
    assert rec_row["alias"] == "recording_001"

    # Creation, cold, cold-end-to-end, reuse, and calibration are all measured separately.
    t_orig = rec_row["timing"]["original"]
    t_prox = rec_row["timing"]["proxy"]
    assert t_orig["cold_wall_s"] == pytest.approx(4.0)
    assert t_orig["reuse_median_wall_s"] == pytest.approx(3.2)
    assert t_orig["calibration_wall_s"] == pytest.approx(0.8)
    assert t_prox["creation_wall_s"] == pytest.approx(1.25)
    assert t_prox["creation_skipped"] is False
    assert t_prox["cold_wall_s"] == pytest.approx(0.9)
    assert t_prox["cold_total_wall_s"] == pytest.approx(2.15)
    assert t_prox["reuse_median_wall_s"] == pytest.approx(0.7)
    assert t_prox["calibration_wall_s"] == pytest.approx(0.2)
    assert rec_row["timing"]["speedups"]["cold_end_to_end"] == pytest.approx(4.0 / 2.15, rel=1e-4)
    assert rec_row["timing"]["speedups"]["reuse_vs_original_reuse"] == pytest.approx(3.2 / 0.7, rel=1e-4)
    assert rec_row["timing"]["speedups"]["calibration"] == pytest.approx(4.0, rel=1e-4)

    # Label scorer ran via benchmark_session_calibration.evaluate and sanitized IDs.
    ls = prof_block["aggregate"]["label_scorer"]
    assert ls["evaluated_recording_count"] == 1
    assert ls["missing_recording_count"] == 1
    assert ls["totals"]["kept_matched_before"] == 2
    assert ls["totals"]["kept_matched_after"] == 2
    assert ls["totals"]["kept_lost"] == 0
    assert ls["recordings"][0]["alias"] == "recording_001"
    assert "video" not in ls["recordings"][0]

    # Scorer artifacts written cleanly to private scorer_dir.
    assert (scorer_dir / "original" / "SECRET_REC_98765.json").is_file()
    assert (scorer_dir / "320p-15fps" / "SECRET_REC_98765.json").is_file()

    # STRICT PRIVACY CHECK: zero leakage of any private path or raw ID anywhere in the report!
    serialized = json.dumps(report)
    forbidden = [
        "SECRET_REC_98765",
        "MISSING_SECRET_ID_4321",
        "private_vault_do_not_leak",
        "alice_private_session",
        "IMG_9999",
        "secret_assets_bundle_dir",
        "secret_triage_labels",
        "secret_proxy_cache",
        "secret_scorer_out",
        str(tmp_path),
    ]
    for token in forbidden:
        assert token not in serialized, f"Leaked private token into report: {token}"

    # Second run with --reuse-existing-proxies skips proxy creation cleanly.
    call_order.clear()
    det_counts["orig"] = det_counts["proxy"] = 0
    report_reuse = bdp.run_benchmark(
        specs,
        secret_assets,
        [profile],
        mac_agent_dir=MAC_AGENT_DIR,
        reuse_runs=1,
        proxy_cache_dir=cache_dir,
        reuse_existing_proxies=True,
    )
    assert "proxy_create" not in call_order
    t_prox_reuse = report_reuse["profiles"]["320p-15fps"]["recordings"][0]["timing"]["proxy"]
    assert t_prox_reuse["creation_skipped"] is True
    assert t_prox_reuse["creation_wall_s"] is None
    assert t_prox_reuse["cold_total_wall_s"] is None
    assert t_prox_reuse["reuse_median_wall_s"] == pytest.approx(0.7)

    # Cache key isolates different --seconds caps so a truncated proxy isn't reused for a full run.
    call_order.clear()
    det_counts["orig"] = det_counts["proxy"] = 0
    bdp.run_benchmark(
        specs,
        secret_assets,
        [profile],
        mac_agent_dir=MAC_AGENT_DIR,
        reuse_runs=0,
        seconds=15.0,
        proxy_cache_dir=cache_dir,
        reuse_existing_proxies=True,
    )
    assert "proxy_create" in call_order


def test_unsupported_camera_and_label_ablation(tmp_path):
    labels = {
        "REC_OK": {
            "duration": 30.0,
            "labels": [
                {"t_s": 10.0, "triage_status": "kept"},
                {"t_s": 20.0, "triage_status": "rejected"},
            ],
        },
        "REC_UNSUP": {
            "duration": 30.0,
            "labels": [{"t_s": 5.0, "triage_status": "kept"}],
        },
    }
    orig = {
        "REC_OK": bdp.DetectorRunResult("ok", 0, 1.0, "cam-a", [[10.0, 0.9], [20.0, 0.7]], [[0.0, 30.0, "cam-a"]], []),
        "REC_UNSUP": bdp.DetectorRunResult("unsupported", 2, 0.5, None, [], [], []),
    }
    prox = {
        "REC_OK": bdp.DetectorRunResult(
            "ok",
            0,
            0.3,
            "cam-a",
            [[10.1, 0.9], [20.1, 0.7]],
            [[0.0, 30.0, "cam-a"]],
            # Event at 20.1 has foreground=0.8 (>= 0.5), so --label-ablation foreground filters it.
            [[10.1, 0.9, 0.0, 0.0, 0.0, 0.0], [20.1, 0.7, 0.0, 0.0, 0.0, 0.8]],
        ),
        "REC_UNSUP": bdp.DetectorRunResult("unsupported", 2, 0.2, None, [], [], []),
    }
    aliases = {"REC_OK": "recording_001", "REC_UNSUP": "recording_002"}
    res = bdp.run_sanitized_label_scorer(
        labels, orig, prox, aliases, tolerance=1.0, ablation="foreground"
    )
    assert res["evaluated_recording_count"] == 2
    assert res["missing_recording_count"] == 0
    assert res["totals"]["kept_matched_before"] == 1
    assert res["totals"]["kept_matched_after"] == 1
    assert res["totals"]["rejected_matched_before"] == 1
    assert res["totals"]["rejected_matched_after"] == 0
    serialized = json.dumps(res)
    assert "REC_OK" not in serialized and "REC_UNSUP" not in serialized


def test_auto_encoder_falls_back_to_libx264_on_hardware_failure(tmp_path, monkeypatch):
    src = tmp_path / "src.mov"
    src.write_bytes(b"source")
    out = tmp_path / "proxy.mp4"
    seen_encoders: list[str] = []

    def fake_run(cmd, **kwargs):
        enc_idx = cmd.index("-c:v") + 1
        enc = cmd[enc_idx]
        seen_encoders.append(enc)
        if enc == "h264_videotoolbox":
            return subprocess.CompletedProcess(cmd, 1, b"", b"hw failed")
        Path(cmd[-1]).write_bytes(b"ok-mp4")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", fake_run)
    profile = bdp.ProxyProfile(name="320p-15fps", short_side=320, encoder="auto")
    wall_s, actual_encoder = bdp.create_detection_proxy("ffmpeg", src, out, profile, has_audio=True)
    assert seen_encoders == ["h264_videotoolbox", "libx264"]
    assert actual_encoder == "libx264"
    assert wall_s >= 0
    assert out.read_bytes() == b"ok-mp4"


# ---------------------------------------------------------------------------
# Real FFmpeg preservation test: rotated portrait MOV + audio + timing
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required")
def test_proxy_creation_preserves_audio_orientation_and_timing(tmp_path):
    orig = tmp_path / "rotated_portrait.mov"
    _create_rotated_portrait_mov(orig, duration_s=4.0, fps=30, dive_time_s=2.0, with_audio=True)

    orig_probe = bdp.probe_media("ffprobe", orig)
    assert orig_probe.coded_width == 640 and orig_probe.coded_height == 360
    assert orig_probe.rotation_deg == 270  # -90 mod 360
    assert orig_probe.display_width == 360 and orig_probe.display_height == 640
    assert orig_probe.orientation == "portrait"
    assert orig_probe.has_audio is True

    proxy_path = tmp_path / "proxy_320p.mp4"
    profile = bdp.ProxyProfile(name="320p-15fps", short_side=320, encoder="libx264")
    wall_s, encoder = bdp.create_detection_proxy(
        "ffmpeg", orig, proxy_path, profile, has_audio=orig_probe.has_audio
    )
    assert wall_s > 0
    assert encoder == "libx264"

    proxy_probe = bdp.probe_media("ffprobe", proxy_path)
    checks = bdp.check_media_preservation(orig_probe, proxy_probe, profile)
    assert checks["audio_preserved"] is True
    assert checks["orientation_preserved"] is True
    assert proxy_probe.rotation_deg == 0
    assert proxy_probe.display_width == 320 and proxy_probe.display_height == 568
    assert proxy_probe.orientation == "portrait"
    assert proxy_probe.avg_fps == pytest.approx(15.0, abs=0.5)
    assert abs(checks["duration_delta_s"]) < 0.25
    assert checks["av_sync_delta_s"] is not None and checks["av_sync_delta_s"] < 0.25

    # Pixel-level upright orientation verification (compare decoded gray 320x320 frames):
    # top-left marker is bright (>200), bottom-right marker is dark (<60) on both.
    def decode_320_gray(video_path: Path) -> np.ndarray:
        raw = subprocess.check_output([
            "ffmpeg", "-nostdin", "-v", "error", "-ss", "0.5", "-i", str(video_path),
            "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=320:320",
            "-pix_fmt", "gray", "-f", "rawvideo", "-",
        ])
        return np.frombuffer(raw, np.uint8).reshape(320, 320)

    orig_frame = decode_320_gray(orig)
    proxy_frame = decode_320_gray(proxy_path)
    assert orig_frame[10:25, 10:25].mean() > 200
    assert proxy_frame[10:25, 10:25].mean() > 200
    assert orig_frame[295:310, 295:310].mean() < 60
    assert proxy_frame[295:310, 295:310].mean() < 60
    assert float(np.mean(np.abs(orig_frame.astype(float) - proxy_frame.astype(float)))) < 12.0

    # Audio-less video should also preserve has_audio=False without failing.
    silent_orig = tmp_path / "silent.mov"
    _create_rotated_portrait_mov(silent_orig, duration_s=2.0, fps=30, dive_time_s=None, with_audio=False)
    silent_probe = bdp.probe_media("ffprobe", silent_orig)
    assert silent_probe.has_audio is False
    silent_proxy = tmp_path / "silent_proxy.mp4"
    bdp.create_detection_proxy("ffmpeg", silent_orig, silent_proxy, profile, has_audio=False)
    silent_proxy_probe = bdp.probe_media("ffprobe", silent_proxy)
    silent_checks = bdp.check_media_preservation(silent_probe, silent_proxy_probe, profile)
    assert silent_checks["audio_preserved"] is True
    assert silent_checks["orientation_preserved"] is True


# ---------------------------------------------------------------------------
# End-to-end synthetic smoke test against the REAL unmodified Mac detector CLI
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required")
def test_synthetic_end_to_end_smoke_with_real_mac_detector_cli(tmp_path, capsys):
    assert (MAC_AGENT_DIR / "src" / "dive_detector" / "__main__.py").is_file()

    private_dir = tmp_path / "private_smoke_corpus"
    private_dir.mkdir()
    orig_mov = private_dir / "SYNTH_PRIVATE_ORIGINAL_42.mov"
    bg = _create_rotated_portrait_mov(
        orig_mov,
        duration_s=12.0,
        fps=30,
        upright_w=360,
        upright_h=640,
        dive_time_s=5.5,
        with_audio=True,
    )

    assets_dir = tmp_path / "private_smoke_assets"
    _create_synthetic_detector_assets(assets_dir, bg)

    manifest_path = tmp_path / "private_manifest.json"
    manifest_path.write_text(json.dumps({"PRIVATE_SMOKE_REC_42": str(orig_mov)}))

    labels_path = tmp_path / "private_labels.json"
    labels_path.write_text(json.dumps({
        "PRIVATE_SMOKE_REC_42": {
            "duration": 12.0,
            "labels": [{"t_s": 5.5, "triage_status": "kept"}],
        }
    }))

    report_path = tmp_path / "report.json"

    exit_code = bdp.main([
        "--manifest", str(manifest_path),
        "--assets", str(assets_dir),
        "--profiles", "320p-15fps",
        "--encoder", "libx264",
        "--reuse-runs", "1",
        "--tolerance", "1.0",
        "--labels", str(labels_path),
        "--report", str(report_path),
        "--verbose",
    ])
    assert exit_code == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report == json.loads(report_path.read_text())
    assert report["schema"] == bdp.SCHEMA_VERSION
    assert report["recording_count"] == 1
    assert report["config"]["assets_fingerprint_sha256"] is not None

    prof = report["profiles"]["320p-15fps"]
    rec = prof["recordings"][0]
    assert rec["alias"] == "recording_001"

    # Real unmodified Mac detector CLI recognized our synthetic camera on both assets.
    assert rec["detection"]["original"]["status"] == "ok"
    assert rec["detection"]["proxy"]["status"] == "ok"
    assert rec["detection"]["original"]["camera"] == "champ-aug22"
    assert rec["detection"]["proxy"]["camera"] == "champ-aug22"
    assert rec["detection"]["original"]["deterministic_across_runs"] is True
    assert rec["detection"]["proxy"]["deterministic_across_runs"] is True

    # Real event detected on both original and proxy with tight 1-to-1 agreement.
    assert rec["detection"]["original"]["event_count"] == 1
    assert rec["detection"]["proxy"]["event_count"] == 1
    assert rec["agreement"]["status_match"] is True
    assert rec["agreement"]["camera_match"] is True
    assert rec["agreement"]["span_overlap_fraction"] == pytest.approx(1.0)
    primary = rec["agreement"]["primary"]
    assert primary["matched_count"] == 1
    assert primary["f1_vs_original"] == 1.0
    assert primary["abs_delta_s"]["max"] <= 0.5

    # Audio, orientation, and timing preserved.
    checks = rec["media"]["checks"]
    assert checks["audio_preserved"] is True
    assert checks["orientation_preserved"] is True
    assert abs(checks["duration_delta_s"]) < 0.25

    # Creation, cold, cold-end-to-end, reuse, and calibration timings all measured separately.
    t_o = rec["timing"]["original"]
    t_p = rec["timing"]["proxy"]
    assert t_o["cold_wall_s"] > 0
    assert t_o["reuse_median_wall_s"] > 0
    assert t_o["calibration_status"] == "ok"
    assert t_o["calibration_wall_s"] > 0
    assert t_p["creation_wall_s"] > 0
    assert t_p["cold_wall_s"] > 0
    assert math.isclose(t_p["cold_total_wall_s"], t_p["creation_wall_s"] + t_p["cold_wall_s"], abs_tol=1e-4)
    assert t_p["reuse_median_wall_s"] > 0
    assert t_p["calibration_status"] == "ok"
    assert t_p["calibration_wall_s"] > 0

    # Existing label scorer matched the synthetic kept dive on both original and proxy.
    ls = prof["aggregate"]["label_scorer"]
    assert ls["totals"]["kept_matched_before"] == 1
    assert ls["totals"]["kept_matched_after"] == 1
    assert ls["totals"]["kept_lost"] == 0

    # No private paths or raw IDs leaked to stdout, report file, or verbose stderr.
    for leak in (
        "PRIVATE_SMOKE_REC_42",
        "SYNTH_PRIVATE_ORIGINAL_42",
        "private_smoke_corpus",
        "private_smoke_assets",
        "private_manifest",
        "private_labels",
        str(tmp_path),
    ):
        assert leak not in captured.out
        assert leak not in captured.err


def test_cache_key_changes_when_source_is_replaced_and_rejects_path_ids(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"first")
    spec, = bdp.load_recordings([source])
    profile = bdp.BUILTIN_PROFILES["320p-15fps"]
    first = bdp._opaque_cache_stem(spec, profile, None)
    source.write_bytes(b"replaced")
    assert bdp._opaque_cache_stem(spec, profile, None) != first
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"../other": source.name}))
    with pytest.raises(ValueError, match="Invalid recording key"):
        bdp.load_recordings([], manifest)
