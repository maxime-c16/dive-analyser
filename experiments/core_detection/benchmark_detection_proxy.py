"""Reproducible offline CLI benchmark: private originals vs detection proxies.

Compares the current unmodified Mac detector CLI (`mac-agent/src/dive_detector`)
on local source recordings versus precomputed small detection proxies using the
exact same detector asset bundle.

Key properties:
- Preserves audio (when present), upright orientation (baking display-matrix
  rotation), and timeline duration/sync in generated detection proxies.
- Measures proxy creation wall time, cold detector CLI wall time (plus
  end-to-end cold = creation + cold scan), reuse detector CLI wall time
  (scanning an already-built proxy without recreating it), and isolated
  calibration wall time separately.
- Computes optimal one-to-one timestamp agreement (Hungarian / linear sum
  assignment) across tolerances, signed/absolute timing offsets, and camera /
  calibration span overlap.
- Optionally invokes `benchmark_session_calibration.evaluate` on private triage
  labels and sanitizes its output.
- Never emits local file paths, filenames, or raw recording IDs in the
  shareable JSON report (or verbose stderr logs).
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

import numpy as np
from scipy.optimize import linear_sum_assignment

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
DEFAULT_MAC_AGENT_DIR = REPO_ROOT / "mac-agent"

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import benchmark_session_calibration as label_scorer

SCHEMA_VERSION = "DETECTION_PROXY_BENCHMARK_V1"
DEFAULT_TOLERANCES = (0.25, 0.5, 1.0, 2.0)


@dataclass(frozen=True)
class ProxyProfile:
    name: str
    short_side: int | None
    square_size: int | None = None
    fps: float = 15.0
    gop: int = 30
    crf: int = 28
    vt_quality: int = 65
    preset: str = "veryfast"
    audio_bitrate: str = "64k"
    audio_sample_rate: int = 24000
    audio_channels: int = 1
    encoder: str = "auto"


BUILTIN_PROFILES: dict[str, ProxyProfile] = {
    "320p-15fps": ProxyProfile(name="320p-15fps", short_side=320),
    "360p-15fps": ProxyProfile(name="360p-15fps", short_side=360),
    "320sq-15fps": ProxyProfile(name="320sq-15fps", short_side=None, square_size=320),
    "480p-15fps": ProxyProfile(name="480p-15fps", short_side=480, crf=26, vt_quality=70),
}


@dataclass(frozen=True)
class RecordingSpec:
    recording_id: str
    alias: str
    path: Path


@dataclass(frozen=True)
class MediaProbe:
    size_bytes: int
    duration_s: float
    video_codec: str | None
    pix_fmt: str | None
    coded_width: int
    coded_height: int
    rotation_deg: int
    display_width: int
    display_height: int
    orientation: str
    avg_fps: float | None
    video_duration_s: float | None
    has_audio: bool
    audio_stream_ordinal: int | None
    audio_codec: str | None
    audio_sample_rate: int | None
    audio_channels: int | None
    audio_duration_s: float | None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "size_bytes": self.size_bytes,
            "duration_s": round(self.duration_s, 4),
            "video_codec": self.video_codec,
            "pix_fmt": self.pix_fmt,
            "coded_width": self.coded_width,
            "coded_height": self.coded_height,
            "rotation_deg": self.rotation_deg,
            "display_width": self.display_width,
            "display_height": self.display_height,
            "orientation": self.orientation,
            "avg_fps": round(self.avg_fps, 4) if self.avg_fps is not None else None,
            "video_duration_s": (
                round(self.video_duration_s, 4) if self.video_duration_s is not None else None
            ),
            "has_audio": self.has_audio,
            "audio_codec": self.audio_codec,
            "audio_sample_rate": self.audio_sample_rate,
            "audio_channels": self.audio_channels,
            "audio_duration_s": (
                round(self.audio_duration_s, 4) if self.audio_duration_s is not None else None
            ),
        }


@dataclass(frozen=True)
class DetectorRunResult:
    status: str  # "ok" | "unsupported" | "error"
    returncode: int
    wall_s: float
    camera: str | None
    events: list[list[float]]
    spans: list[list[Any]]
    occlusion_events: list[list[float]]
    error_summary: str | None = None

    def to_scorer_payload(self) -> dict[str, Any]:
        if self.status == "unsupported":
            return {"status": "unsupported"}
        if self.status != "ok":
            return {"status": "error"}
        return {"camera": self.camera, "events": self.events}

    def to_diagnostics_payload(self) -> dict[str, Any]:
        return {"events": self.occlusion_events, "spans": self.spans}


@dataclass(frozen=True)
class CalibrationResult:
    status: str  # "ok" | "unsupported" | "error" | "skipped"
    wall_s: float | None
    span_count: int | None


# ---------------------------------------------------------------------------
# Input loading & privacy helpers
# ---------------------------------------------------------------------------

def load_recordings(
    videos: list[Path],
    manifest_path: Path | None = None,
) -> list[RecordingSpec]:
    """Load and deterministically alias local recordings without exposing paths."""
    raw_entries: list[tuple[str, Path]] = []
    if manifest_path is not None:
        manifest_dir = manifest_path.resolve().parent
        data = json.loads(manifest_path.read_text())
        if isinstance(data, dict) and "recordings" in data and isinstance(data["recordings"], list):
            items = data["recordings"]
            for idx, item in enumerate(items):
                if isinstance(item, str):
                    p = Path(item)
                    p = p if p.is_absolute() else (manifest_dir / p)
                    raw_entries.append((p.stem, p.resolve()))
                elif isinstance(item, dict) and "path" in item:
                    p = Path(item["path"])
                    p = p if p.is_absolute() else (manifest_dir / p)
                    rec_id = str(item.get("id") or p.stem or f"item_{idx}")
                    raw_entries.append((rec_id, p.resolve()))
                else:
                    raise ValueError("Unsupported manifest recording entry.")
        elif isinstance(data, dict):
            for rec_id, value in data.items():
                if isinstance(value, str):
                    p = Path(value)
                elif isinstance(value, dict) and "path" in value:
                    p = Path(value["path"])
                else:
                    raise ValueError("Unsupported manifest mapping value.")
                p = p if p.is_absolute() else (manifest_dir / p)
                raw_entries.append((str(rec_id), p.resolve()))
        elif isinstance(data, list):
            for idx, item in enumerate(data):
                if isinstance(item, str):
                    p = Path(item)
                    p = p if p.is_absolute() else (manifest_dir / p)
                    raw_entries.append((p.stem, p.resolve()))
                elif isinstance(item, dict) and "path" in item:
                    p = Path(item["path"])
                    p = p if p.is_absolute() else (manifest_dir / p)
                    rec_id = str(item.get("id") or p.stem or f"item_{idx}")
                    raw_entries.append((rec_id, p.resolve()))
                else:
                    raise ValueError("Unsupported manifest list entry.")
        else:
            raise ValueError("Manifest JSON must be an object or a list.")

    for video in videos:
        resolved = video.resolve()
        raw_entries.append((resolved.stem, resolved))

    if not raw_entries:
        raise ValueError("Provide at least one recording via positional paths or --manifest.")

    # Sort deterministically by (recording_id, resolved path) and verify uniqueness.
    raw_entries.sort(key=lambda row: (row[0], str(row[1])))
    seen_ids: set[str] = set()
    specs: list[RecordingSpec] = []
    for index, (rec_id, path) in enumerate(raw_entries, start=1):
        if not rec_id or Path(rec_id).name != rec_id or rec_id in (".", ".."):
            raise ValueError(f"Invalid recording key at index {index}.")
        if rec_id in seen_ids:
            raise ValueError(f"Duplicate recording key detected at index {index}.")
        if not path.is_file():
            raise FileNotFoundError(f"Input recording #{index} does not exist.")
        seen_ids.add(rec_id)
        specs.append(RecordingSpec(recording_id=rec_id, alias=f"recording_{index:03d}", path=path))
    return specs


def assets_fingerprint(assets_dir: Path) -> str | None:
    """Deterministic SHA-256 over detector bundle files without leaking paths."""
    if not assets_dir.is_dir():
        return None
    files = sorted(p for p in assets_dir.iterdir() if p.is_file() and p.suffix == ".npz")
    if not files:
        return None
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
    return digest.hexdigest()


def _opaque_cache_stem(
    recording: RecordingSpec,
    profile: ProxyProfile,
    seconds: float | None,
) -> str:
    stat = recording.path.stat()
    payload = json.dumps(
        {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "recording_id": recording.recording_id,
            "path": str(recording.path),
            "profile": asdict(profile),
            "seconds": seconds,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Media probing & proxy creation
# ---------------------------------------------------------------------------

def _parse_fraction(text: str | None) -> float | None:
    if not text or text == "0/0":
        return None
    if "/" in text:
        num_s, _, den_s = text.partition("/")
        try:
            num, den = float(num_s), float(den_s)
        except ValueError:
            return None
        if den == 0:
            return None
        val = num / den
        return val if math.isfinite(val) and val > 0 else None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0 else None


def _parse_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _extract_rotation_deg(video_stream: dict[str, Any]) -> int:
    for item in video_stream.get("side_data_list", []) or []:
        if "rotation" in item:
            rot = _parse_float(item.get("rotation"))
            if rot is not None:
                return int(round(rot)) % 360
    tags = video_stream.get("tags") or {}
    if "rotate" in tags:
        rot = _parse_float(tags.get("rotate"))
        if rot is not None:
            return int(round(rot)) % 360
    return 0


def _orientation_label(width: int, height: int) -> str:
    if width > height:
        return "landscape"
    if height > width:
        return "portrait"
    return "square"


def probe_media(ffprobe: str, path: Path) -> MediaProbe:
    """Probe technical media properties needed for preservation checks."""
    raw = subprocess.check_output(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        stderr=subprocess.DEVNULL,
    )
    payload = json.loads(raw)
    streams = payload.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError("No video stream found.")

    audio = None
    audio_ordinal: int | None = None
    seen_audio = 0
    for s in streams:
        if s.get("codec_type") != "audio":
            continue
        ordinal = seen_audio
        seen_audio += 1
        a_dur = _parse_float(s.get("duration"))
        if a_dur is not None and a_dur <= 0:
            continue
        audio = s
        audio_ordinal = ordinal
        break

    coded_w = int(video["width"])
    coded_h = int(video["height"])
    rotation = _extract_rotation_deg(video)
    if rotation % 180 == 90:
        display_w, display_h = coded_h, coded_w
    else:
        display_w, display_h = coded_w, coded_h

    fmt_dur = _parse_float((payload.get("format") or {}).get("duration"))
    vid_dur = _parse_float(video.get("duration"))
    aud_dur = _parse_float(audio.get("duration")) if audio is not None else None
    duration = fmt_dur if fmt_dur is not None else (vid_dur or 0.0)

    avg_fps = _parse_fraction(video.get("avg_frame_rate")) or _parse_fraction(video.get("r_frame_rate"))
    sample_rate = int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None
    channels = int(audio["channels"]) if audio and audio.get("channels") else None

    return MediaProbe(
        size_bytes=path.stat().st_size,
        duration_s=duration,
        video_codec=video.get("codec_name"),
        pix_fmt=video.get("pix_fmt"),
        coded_width=coded_w,
        coded_height=coded_h,
        rotation_deg=rotation,
        display_width=display_w,
        display_height=display_h,
        orientation=_orientation_label(display_w, display_h),
        avg_fps=avg_fps,
        video_duration_s=vid_dur,
        has_audio=audio is not None,
        audio_stream_ordinal=audio_ordinal,
        audio_codec=audio.get("codec_name") if audio is not None else None,
        audio_sample_rate=sample_rate,
        audio_channels=channels,
        audio_duration_s=aud_dur,
    )


def build_proxy_video_filter(profile: ProxyProfile) -> str:
    """Build FFmpeg video filter preserving upright orientation and exact CFR timing.

    Relies on FFmpeg's default autorotate (never passes -noautorotate) so
    display-matrix rotation metadata is baked into upright pixel dimensions.
    Applies fps decimation before scaling to minimize proxy creation work.
    """
    fps_str = f"{profile.fps:g}"
    if profile.square_size is not None:
        s = int(profile.square_size)
        scale_expr = f"scale={s}:{s}"
    else:
        assert profile.short_side is not None
        s = int(profile.short_side)
        # Preserve aspect ratio & upright orientation, avoid upscaling tiny inputs,
        # and guarantee even pixel dimensions for yuv420p/H.264.
        w_expr = f"if(gte(iw,ih),max(2,trunc(iw*min(ih,{s})/ih/2)*2),max(2,trunc(min(iw,{s})/2)*2))"
        h_expr = f"if(gte(iw,ih),max(2,trunc(min(ih,{s})/2)*2),max(2,trunc(ih*min(iw,{s})/iw/2)*2))"
        scale_expr = f"scale=w='{w_expr}':h='{h_expr}'"
    return f"fps={fps_str},{scale_expr},setsar=1,format=yuv420p"


def build_proxy_ffmpeg_command(
    ffmpeg: str,
    source: Path,
    output: Path,
    profile: ProxyProfile,
    *,
    has_audio: bool,
    encoder: str,
    audio_stream_ordinal: int = 0,
    seconds: float | None = None,
) -> list[str]:
    """Build an FFmpeg command for one detection proxy attempt."""
    cmd: list[str] = [ffmpeg, "-nostdin", "-y", "-v", "error"]
    if encoder == "h264_videotoolbox":
        cmd.extend(["-hwaccel", "videotoolbox"])
    cmd.extend(["-i", str(source)])
    if seconds is not None:
        cmd.extend(["-t", f"{seconds:g}"])

    cmd.extend(["-map", "0:v:0"])
    if has_audio:
        cmd.extend(["-map", f"0:a:{audio_stream_ordinal}"])
    else:
        cmd.append("-an")

    cmd.extend([
        "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1",
        "-vf", build_proxy_video_filter(profile),
    ])

    if encoder == "h264_videotoolbox":
        cmd.extend([
            "-c:v", "h264_videotoolbox",
            "-q:v", str(profile.vt_quality),
            "-allow_sw", "1",
            "-g", str(profile.gop),
            "-pix_fmt", "yuv420p",
        ])
    elif encoder == "libx264":
        cmd.extend([
            "-c:v", "libx264",
            "-preset", profile.preset,
            "-crf", str(profile.crf),
            "-profile:v", "main",
            "-g", str(profile.gop),
            "-pix_fmt", "yuv420p",
        ])
    else:
        raise ValueError(f"Unsupported encoder: {encoder}")

    if has_audio:
        cmd.extend([
            "-c:a", "aac",
            "-ac", str(profile.audio_channels),
            "-ar", str(profile.audio_sample_rate),
            "-b:a", profile.audio_bitrate,
        ])

    cmd.extend(["-movflags", "+faststart", str(output)])
    return cmd


def _encoder_candidates(encoder_mode: str, *, is_mac: bool) -> list[str]:
    if encoder_mode == "auto":
        return ["h264_videotoolbox", "libx264"] if is_mac else ["libx264"]
    if encoder_mode in ("h264_videotoolbox", "libx264"):
        return [encoder_mode]
    raise ValueError(f"Unknown encoder mode: {encoder_mode}")


def create_detection_proxy(
    ffmpeg: str,
    source: Path,
    output: Path,
    profile: ProxyProfile,
    *,
    has_audio: bool,
    audio_stream_ordinal: int = 0,
    seconds: float | None = None,
) -> tuple[float, str]:
    """Create a small detection proxy and return (creation_wall_s, actual_encoder)."""
    output.parent.mkdir(parents=True, exist_ok=True)
    candidates = _encoder_candidates(profile.encoder, is_mac=sys.platform == "darwin")
    last_returncode = 1
    # Include failed hardware attempts in the real cost of building the proxy.
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        for encoder in candidates:
            tmp_out = Path(tmp) / f"{encoder}.mp4"
            cmd = build_proxy_ffmpeg_command(
                ffmpeg, source, tmp_out, profile, has_audio=has_audio, encoder=encoder,
                audio_stream_ordinal=audio_stream_ordinal, seconds=seconds,
            )
            proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
            if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
                os.replace(tmp_out, output)
                return time.perf_counter() - t0, encoder
            last_returncode = proc.returncode
    raise RuntimeError(f"Proxy creation failed (exit {last_returncode}).")


def check_media_preservation(
    original: MediaProbe,
    proxy: MediaProbe,
    profile: ProxyProfile,
    *,
    seconds: float | None = None,
) -> dict[str, Any]:
    """Verify audio, upright orientation, and timing preservation."""
    expected_duration = (
        min(original.duration_s, seconds) if seconds is not None else original.duration_s
    )
    duration_delta_s = proxy.duration_s - expected_duration

    av_sync_delta_s: float | None = None
    if proxy.has_audio and proxy.video_duration_s is not None and proxy.audio_duration_s is not None:
        av_sync_delta_s = abs(proxy.video_duration_s - proxy.audio_duration_s)

    audio_preserved = (proxy.has_audio == original.has_audio)
    # Proxy must have baked upright pixels (rotation_deg == 0).
    # Non-square profiles must also preserve portrait/landscape/square orientation.
    upright = (proxy.rotation_deg % 360 == 0)
    if profile.square_size is not None:
        orientation_preserved = upright
    else:
        orientation_preserved = upright and (proxy.orientation == original.orientation)

    size_ratio = (proxy.size_bytes / original.size_bytes) if original.size_bytes > 0 else None
    bytes_saved = original.size_bytes - proxy.size_bytes

    return {
        "audio_preserved": audio_preserved,
        "orientation_preserved": orientation_preserved,
        "proxy_rotation_deg": proxy.rotation_deg,
        "expected_duration_s": round(expected_duration, 4),
        "duration_delta_s": round(duration_delta_s, 4),
        "av_sync_delta_s": round(av_sync_delta_s, 4) if av_sync_delta_s is not None else None,
        "size_ratio": round(size_ratio, 6) if size_ratio is not None else None,
        "bytes_saved": bytes_saved,
    }


# ---------------------------------------------------------------------------
# Mac detector CLI runner & isolated calibration timing
# ---------------------------------------------------------------------------

def run_mac_detector_cli(
    video: Path,
    assets: Path,
    *,
    mac_agent_dir: Path,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    seconds: float | None = None,
    global_camera: bool = False,
    standard_decode: bool = False,
    python_executable: str = sys.executable,
) -> DetectorRunResult:
    """Invoke the unmodified Mac detector CLI (`python -m src.dive_detector`)."""
    with tempfile.TemporaryDirectory(prefix="det-occ-") as occ_dir:
        occ_path = Path(occ_dir) / "occlusion.json"
        cmd = [
            python_executable, "-m", "src.dive_detector", str(video),
            "--assets", str(assets),
            "--ffmpeg", ffmpeg,
            "--ffprobe", ffprobe,
            "--occlusion-report", str(occ_path),
        ]
        if seconds is not None:
            cmd.extend(["--seconds", f"{seconds:g}"])
        if global_camera:
            cmd.append("--global-camera")
        if standard_decode:
            cmd.append("--standard-decode")

        t0 = time.perf_counter()
        proc = subprocess.run(
            cmd,
            cwd=str(mac_agent_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        wall_s = time.perf_counter() - t0

        spans: list[list[Any]] = []
        occlusion_events: list[list[float]] = []
        if occ_path.is_file():
            try:
                occ_data = json.loads(occ_path.read_text())
                spans = list(occ_data.get("spans", []))
                occlusion_events = list(occ_data.get("events", []))
            except (OSError, ValueError):
                pass

    if proc.returncode == 2:
        return DetectorRunResult(
            status="unsupported",
            returncode=2,
            wall_s=wall_s,
            camera=None,
            events=[],
            spans=[],
            occlusion_events=[],
        )
    if proc.returncode != 0:
        return DetectorRunResult(
            status="error",
            returncode=proc.returncode,
            wall_s=wall_s,
            camera=None,
            events=[],
            spans=spans,
            occlusion_events=occlusion_events,
            error_summary=f"detector_exit_{proc.returncode}",
        )
    payload = json.loads(proc.stdout)
    return DetectorRunResult(
        status="ok",
        returncode=0,
        wall_s=wall_s,
        camera=payload.get("camera"),
        events=list(payload.get("events", [])),
        spans=spans,
        occlusion_events=occlusion_events,
    )


_CALIBRATION_PROBE_SNIPPET = """
import json, math, subprocess, sys, time
from pathlib import Path
import cv2
from src.dive_detector.camera_match import UnknownCamera, camera_spans, match_recording

video = Path(sys.argv[1])
assets = Path(sys.argv[2])
ffmpeg = sys.argv[3]
ffprobe = sys.argv[4]
seconds = None if sys.argv[5] == "" else float(sys.argv[5])
global_camera = sys.argv[6] == "1"

t0 = time.perf_counter()
probe = json.loads(subprocess.check_output([
    ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video),
]))
next(item for item in probe["streams"] if item.get("codec_type") == "video")
duration = float(probe["format"]["duration"])
end = duration if seconds is None else min(duration, seconds)
if not math.isfinite(end) or end < 0.5:
    raise ValueError("Invalid source duration.")
cv2.setNumThreads(1)
geometry = json.loads(Path("src/dive_detector/crossing_cameras.json").read_text())
source = (ffmpeg, video, 0, end, geometry, assets / "camera_references.npz")
try:
    spans = (
        [(0, end, match_recording(*source), None)]
        if global_camera else camera_spans(*source, backgrounds=True)
    )
    elapsed = time.perf_counter() - t0
    print(json.dumps({"status": "ok", "wall_s": elapsed, "span_count": len(spans)}))
except UnknownCamera:
    elapsed = time.perf_counter() - t0
    print(json.dumps({"status": "unsupported", "wall_s": elapsed, "span_count": 0}))
""".strip()


def measure_calibration_phase(
    video: Path,
    assets: Path,
    *,
    mac_agent_dir: Path,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    seconds: float | None = None,
    global_camera: bool = False,
    python_executable: str = sys.executable,
) -> CalibrationResult:
    """Measure the Mac detector's calibration phase alone (probe + camera_spans)."""
    cmd = [
        python_executable,
        "-c",
        _CALIBRATION_PROBE_SNIPPET,
        str(video),
        str(assets),
        ffmpeg,
        ffprobe,
        "" if seconds is None else f"{seconds:g}",
        "1" if global_camera else "0",
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(mac_agent_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return CalibrationResult(status="error", wall_s=None, span_count=None)
    payload = json.loads(proc.stdout)
    return CalibrationResult(
        status=str(payload["status"]),
        wall_s=float(payload["wall_s"]),
        span_count=int(payload["span_count"]),
    )


# ---------------------------------------------------------------------------
# One-to-one timestamp & span agreement
# ---------------------------------------------------------------------------

def match_timestamps_one_to_one(
    original_events: list[list[float]],
    proxy_events: list[list[float]],
    tolerance_s: float,
) -> list[tuple[int, int]]:
    """Optimal one-to-one pairing within tolerance_s (max matches, min |dt|)."""
    m = len(original_events)
    n = len(proxy_events)
    if m == 0 or n == 0:
        return []
    orig_t = np.array([float(e[0]) for e in original_events], dtype=float)
    prox_t = np.array([float(e[0]) for e in proxy_events], dtype=float)
    cost = np.abs(orig_t[:, None] - prox_t[None, :])
    admissible = cost <= tolerance_s
    # Unmatched penalty strictly exceeds the maximum possible sum of admissible costs.
    penalty = 1e6 + (tolerance_s + 1.0) * (max(m, n) + 1)
    rows, cols = linear_sum_assignment(np.where(admissible, cost, penalty))
    return [(int(i), int(j)) for i, j in zip(rows, cols) if admissible[i, j]]


def summarize_timestamp_agreement(
    original_events: list[list[float]],
    proxy_events: list[list[float]],
    tolerance_s: float,
) -> dict[str, Any]:
    """Compute one-to-one timestamp agreement metrics at a single tolerance."""
    pairs = match_timestamps_one_to_one(original_events, proxy_events, tolerance_s)
    m = len(original_events)
    n = len(proxy_events)
    k = len(pairs)
    union = m + n - k

    signed_deltas = [float(proxy_events[j][0]) - float(original_events[i][0]) for i, j in pairs]
    abs_deltas = [abs(d) for d in signed_deltas]
    score_deltas = [
        abs(float(proxy_events[j][1]) - float(original_events[i][1]))
        for i, j in pairs
        if len(original_events[i]) > 1 and len(proxy_events[j]) > 1
    ]

    return {
        "tolerance_s": tolerance_s,
        "original_count": m,
        "proxy_count": n,
        "matched_count": k,
        "original_only_count": m - k,
        "proxy_only_count": n - k,
        "recall_vs_original": round(k / m, 6) if m else None,
        "precision_vs_original": round(k / n, 6) if n else None,
        "f1_vs_original": round((2 * k) / (m + n), 6) if (m + n) else 1.0,
        "jaccard": round(k / union, 6) if union else 1.0,
        "abs_delta_s": _distribution_stats(abs_deltas),
        "signed_delta_s": _signed_distribution_stats(signed_deltas),
        "score_abs_delta": _distribution_stats(score_deltas),
        "_raw_signed_deltas": signed_deltas,
        "_raw_abs_deltas": abs_deltas,
    }


def _strip_private_raw(agreement_row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in agreement_row.items() if not k.startswith("_")}


def _distribution_stats(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    arr = np.asarray(values, dtype=float)
    return {
        "mean": round(float(np.mean(arr)), 6),
        "median": round(float(np.median(arr)), 6),
        "p90": round(float(np.percentile(arr, 90)), 6),
        "max": round(float(np.max(arr)), 6),
    }


def _signed_distribution_stats(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    arr = np.asarray(values, dtype=float)
    return {
        "mean": round(float(np.mean(arr)), 6),
        "median": round(float(np.median(arr)), 6),
        "min": round(float(np.min(arr)), 6),
        "max": round(float(np.max(arr)), 6),
    }


def compute_span_overlap_fraction(
    original_spans: list[list[Any]],
    proxy_spans: list[list[Any]],
    *,
    original_status: str,
    proxy_status: str,
) -> float | None:
    """Fraction of timeline where original and proxy assign the same camera."""
    if not original_spans and not proxy_spans:
        if original_status == "unsupported" and proxy_status == "unsupported":
            return 1.0
        return None
    if not original_spans or not proxy_spans:
        return 0.0

    boundaries = sorted({
        float(t)
        for spans in (original_spans, proxy_spans)
        for start, stop, _ in spans
        for t in (start, stop)
    })
    if len(boundaries) < 2:
        return None

    def label_at(spans: list[list[Any]], midpoint: float) -> tuple[bool, str | None]:
        for start, stop, cam in spans:
            if float(start) <= midpoint < float(stop):
                return True, cam
        return False, None

    total = 0.0
    agreed = 0.0
    for a, b in zip(boundaries, boundaries[1:]):
        if b <= a:
            continue
        mid = (a + b) / 2.0
        cov_o, cam_o = label_at(original_spans, mid)
        cov_p, cam_p = label_at(proxy_spans, mid)
        if not cov_o and not cov_p:
            continue
        total += b - a
        if cov_o and cov_p and cam_o == cam_p:
            agreed += b - a
    return round(agreed / total, 6) if total > 0 else None


# ---------------------------------------------------------------------------
# Optional integration with existing label scorer (sanitized)
# ---------------------------------------------------------------------------

def run_sanitized_label_scorer(
    label_data: dict[str, Any],
    original_results: dict[str, DetectorRunResult],
    proxy_results: dict[str, DetectorRunResult],
    alias_by_id: dict[str, str],
    *,
    tolerance: float,
    ablation: str | None = None,
    profile_name: str = "proxy",
) -> dict[str, Any]:
    """Run `benchmark_session_calibration.evaluate` and sanitize all raw IDs."""
    def _write_variant(directory: Path, results_by_id: dict[str, DetectorRunResult]) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        diag_dir = directory / "diagnostics"
        diag_dir.mkdir(parents=True, exist_ok=True)
        for rec_id, res in results_by_id.items():
            (directory / f"{rec_id}.json").write_text(
                json.dumps(res.to_scorer_payload(), allow_nan=False)
            )
            if res.status == "ok":
                (diag_dir / f"{rec_id}.json").write_text(
                    json.dumps(res.to_diagnostics_payload(), allow_nan=False)
                )

    def _evaluate_in(root: Path) -> dict[str, Any]:
        baseline_dir = root / "original"
        variant_dir = root / profile_name
        _write_variant(baseline_dir, original_results)
        _write_variant(variant_dir, proxy_results)
        # Score only current inputs, regardless of earlier files in a retained directory.
        eligible = {key: value for key, value in label_data.items() if key in alias_by_id}
        raw = label_scorer.evaluate(eligible, baseline_dir, variant_dir, tolerance, ablation=ablation)
        sanitized_rows = []
        unmapped_counter = 0
        for row in raw["recordings"]:
            rec_id = str(row["video"])
            alias = alias_by_id.get(rec_id)
            if alias is None:
                unmapped_counter += 1
                alias = f"unmapped_{unmapped_counter:03d}"
            clean_row = {"alias": alias}
            for key, value in row.items():
                if key == "video":
                    continue
                clean_row[key] = value
            sanitized_rows.append(clean_row)
        return {
            "tolerance_s": tolerance,
            "ablation": ablation,
            "evaluated_recording_count": len(sanitized_rows),
            "missing_recording_count": len(raw["missing_recordings"]) + len(label_data) - len(eligible),
            "totals": raw["totals"],
            "recordings": sanitized_rows,
        }

    with tempfile.TemporaryDirectory(prefix="det-scorer-") as tmp:
        return _evaluate_in(Path(tmp))


# ---------------------------------------------------------------------------
# Benchmark orchestration & aggregation
# ---------------------------------------------------------------------------

def _safe_ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def _deterministic_check(cold: DetectorRunResult, reuses: list[DetectorRunResult]) -> bool:
    for run in reuses:
        if run.status != cold.status or run.camera != cold.camera or run.events != cold.events:
            return False
    return True


def _run_asset_timings(
    video: Path,
    assets: Path,
    *,
    mac_agent_dir: Path,
    ffmpeg: str,
    ffprobe: str,
    seconds: float | None,
    global_camera: bool,
    standard_decode: bool,
    reuse_runs: int,
    measure_calibration: bool,
    python_executable: str,
) -> tuple[DetectorRunResult, list[DetectorRunResult], CalibrationResult]:
    cold = run_mac_detector_cli(
        video,
        assets,
        mac_agent_dir=mac_agent_dir,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        seconds=seconds,
        global_camera=global_camera,
        standard_decode=standard_decode,
        python_executable=python_executable,
    )
    reuses = [
        run_mac_detector_cli(
            video,
            assets,
            mac_agent_dir=mac_agent_dir,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            seconds=seconds,
            global_camera=global_camera,
            standard_decode=standard_decode,
            python_executable=python_executable,
        )
        for _ in range(reuse_runs)
    ]
    if measure_calibration:
        calibration = measure_calibration_phase(
            video,
            assets,
            mac_agent_dir=mac_agent_dir,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            seconds=seconds,
            global_camera=global_camera,
            python_executable=python_executable,
        )
    else:
        calibration = CalibrationResult(status="skipped", wall_s=None, span_count=None)
    return cold, reuses, calibration


def _summarize_timing_block(
    cold: DetectorRunResult,
    reuses: list[DetectorRunResult],
    calibration: CalibrationResult,
    *,
    creation_wall_s: float | None = None,
    creation_skipped: bool = False,
    actual_encoder: str | None = None,
) -> dict[str, Any]:
    reuse_walls = [round(r.wall_s, 6) for r in reuses]
    reuse_median = statistics.median([r.wall_s for r in reuses]) if reuses else None
    reuse_mean = statistics.mean([r.wall_s for r in reuses]) if reuses else None
    ref_for_scan = reuse_median if reuse_median is not None else cold.wall_s
    est_scan = (
        max(0.0, ref_for_scan - calibration.wall_s)
        if calibration.wall_s is not None
        else None
    )
    block: dict[str, Any] = {
        "cold_wall_s": round(cold.wall_s, 6),
        "reuse_runs_wall_s": reuse_walls,
        "reuse_median_wall_s": round(reuse_median, 6) if reuse_median is not None else None,
        "reuse_mean_wall_s": round(reuse_mean, 6) if reuse_mean is not None else None,
        "calibration_wall_s": round(calibration.wall_s, 6) if calibration.wall_s is not None else None,
        "calibration_status": calibration.status,
        "estimated_scan_wall_s": round(est_scan, 6) if est_scan is not None else None,
    }
    if creation_wall_s is not None or creation_skipped or actual_encoder is not None:
        cold_total = (creation_wall_s + cold.wall_s) if creation_wall_s is not None else None
        block["creation_wall_s"] = round(creation_wall_s, 6) if creation_wall_s is not None else None
        block["creation_skipped"] = creation_skipped
        block["actual_encoder"] = actual_encoder
        block["cold_total_wall_s"] = round(cold_total, 6) if cold_total is not None else None
    return block


def run_benchmark(
    recordings: list[RecordingSpec],
    assets: Path,
    profiles: list[ProxyProfile],
    *,
    mac_agent_dir: Path = DEFAULT_MAC_AGENT_DIR,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    seconds: float | None = None,
    global_camera: bool = False,
    standard_decode: bool = False,
    reuse_runs: int = 1,
    primary_tolerance_s: float = 1.0,
    tolerances_s: tuple[float, ...] = DEFAULT_TOLERANCES,
    measure_calibration: bool = True,
    labels_path: Path | None = None,
    label_tolerance_s: float = 1.0,
    label_ablation: str | None = None,
    proxy_cache_dir: Path | None = None,
    reuse_existing_proxies: bool = False,
    scorer_artifacts_dir: Path | None = None,
    verbose: bool = False,
    python_executable: str = sys.executable,
) -> dict[str, Any]:
    """Run the full original-vs-proxy detection benchmark and return a sanitized report."""
    if not assets.is_dir():
        raise FileNotFoundError("Detector assets directory does not exist.")
    if not (mac_agent_dir / "src" / "dive_detector" / "__main__.py").is_file():
        raise FileNotFoundError("mac-agent detector CLI entrypoint not found.")

    all_tolerances = tuple(sorted({*tolerances_s, primary_tolerance_s}))
    label_data = json.loads(labels_path.read_text()) if labels_path is not None else None
    alias_by_id = {rec.recording_id: rec.alias for rec in recordings}

    def _log(msg: str) -> None:
        if verbose:
            print(msg, file=sys.stderr, flush=True)

    # Phase A: Run originals FIRST before proxy creation so original cold runs
    # are not artificially warmed by reading the original during transcoding.
    orig_probes: dict[str, MediaProbe] = {}
    orig_cold: dict[str, DetectorRunResult] = {}
    orig_reuses: dict[str, list[DetectorRunResult]] = {}
    orig_cal: dict[str, CalibrationResult] = {}

    for rec in recordings:
        _log(f"[{rec.alias}] probing and running detector on original...")
        orig_probes[rec.recording_id] = probe_media(ffprobe, rec.path)
        cold, reuses, cal = _run_asset_timings(
            rec.path,
            assets,
            mac_agent_dir=mac_agent_dir,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            seconds=seconds,
            global_camera=global_camera,
            standard_decode=standard_decode,
            reuse_runs=reuse_runs,
            measure_calibration=measure_calibration,
            python_executable=python_executable,
        )
        orig_cold[rec.recording_id] = cold
        orig_reuses[rec.recording_id] = reuses
        orig_cal[rec.recording_id] = cal

    # Persist original scorer artifacts if requested even when --labels is omitted.
    if scorer_artifacts_dir is not None:
        orig_dir = scorer_artifacts_dir / "original"
        orig_diag_dir = orig_dir / "diagnostics"
        orig_dir.mkdir(parents=True, exist_ok=True)
        orig_diag_dir.mkdir(parents=True, exist_ok=True)
        for rec in recordings:
            res = orig_cold[rec.recording_id]
            (orig_dir / f"{rec.recording_id}.json").write_text(
                json.dumps(res.to_scorer_payload(), allow_nan=False)
            )
            if res.status == "ok":
                (orig_diag_dir / f"{rec.recording_id}.json").write_text(
                    json.dumps(res.to_diagnostics_payload(), allow_nan=False)
                )

    # Phase B: Build and benchmark each proxy profile.
    profile_reports: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="det-proxy-bench-") as ephemeral_dir:
        proxy_root = proxy_cache_dir if proxy_cache_dir is not None else Path(ephemeral_dir)
        for profile in profiles:
            rec_rows: list[dict[str, Any]] = []
            proxy_cold_by_id: dict[str, DetectorRunResult] = {}
            raw_agreement_by_tol: dict[float, list[dict[str, Any]]] = {t: [] for t in all_tolerances}

            for rec in recordings:
                _log(f"[{rec.alias}] profile={profile.name}: proxy build + scan...")
                orig_probe = orig_probes[rec.recording_id]
                proxy_path = proxy_root / profile.name / f"{_opaque_cache_stem(rec, profile, seconds)}.mp4"

                if reuse_existing_proxies and proxy_path.is_file() and proxy_path.stat().st_size > 0:
                    creation_wall_s: float | None = None
                    creation_skipped = True
                    actual_encoder: str | None = None
                else:
                    creation_wall_s, actual_encoder = create_detection_proxy(
                        ffmpeg,
                        rec.path,
                        proxy_path,
                        profile,
                        has_audio=orig_probe.has_audio,
                        audio_stream_ordinal=orig_probe.audio_stream_ordinal or 0,
                        seconds=seconds,
                    )
                    creation_skipped = False

                proxy_probe = probe_media(ffprobe, proxy_path)
                media_checks = check_media_preservation(
                    orig_probe, proxy_probe, profile, seconds=seconds
                )

                p_cold, p_reuses, p_cal = _run_asset_timings(
                    proxy_path,
                    assets,
                    mac_agent_dir=mac_agent_dir,
                    ffmpeg=ffmpeg,
                    ffprobe=ffprobe,
                    seconds=seconds,
                    global_camera=global_camera,
                    standard_decode=standard_decode,
                    reuse_runs=reuse_runs,
                    measure_calibration=measure_calibration,
                    python_executable=python_executable,
                )
                proxy_cold_by_id[rec.recording_id] = p_cold

                if scorer_artifacts_dir is not None:
                    p_dir = scorer_artifacts_dir / profile.name
                    p_diag_dir = p_dir / "diagnostics"
                    p_dir.mkdir(parents=True, exist_ok=True)
                    p_diag_dir.mkdir(parents=True, exist_ok=True)
                    (p_dir / f"{rec.recording_id}.json").write_text(
                        json.dumps(p_cold.to_scorer_payload(), allow_nan=False)
                    )
                    if p_cold.status == "ok":
                        (p_diag_dir / f"{rec.recording_id}.json").write_text(
                            json.dumps(p_cold.to_diagnostics_payload(), allow_nan=False)
                        )

                o_cold = orig_cold[rec.recording_id]
                o_reuses = orig_reuses[rec.recording_id]
                o_cal = orig_cal[rec.recording_id]

                orig_timing = _summarize_timing_block(o_cold, o_reuses, o_cal)
                prox_timing = _summarize_timing_block(
                    p_cold,
                    p_reuses,
                    p_cal,
                    creation_wall_s=creation_wall_s,
                    creation_skipped=creation_skipped,
                    actual_encoder=actual_encoder,
                )

                proxy_reuse_ref = prox_timing["reuse_median_wall_s"]
                orig_reuse_ref = orig_timing["reuse_median_wall_s"]
                speedups = {
                    "cold_end_to_end": _safe_ratio(
                        orig_timing["cold_wall_s"], prox_timing.get("cold_total_wall_s")
                    ),
                    "cold_scan_only": _safe_ratio(
                        orig_timing["cold_wall_s"], prox_timing["cold_wall_s"]
                    ),
                    "reuse_vs_original_cold": _safe_ratio(
                        orig_timing["cold_wall_s"], proxy_reuse_ref
                    ),
                    "reuse_vs_original_reuse": _safe_ratio(
                        orig_reuse_ref, proxy_reuse_ref
                    ),
                    "calibration": _safe_ratio(
                        orig_timing["calibration_wall_s"], prox_timing["calibration_wall_s"]
                    ),
                }

                by_tol_public: dict[str, dict[str, Any]] = {}
                for tol in all_tolerances:
                    ag = summarize_timestamp_agreement(o_cold.events, p_cold.events, tol)
                    raw_agreement_by_tol[tol].append(ag)
                    by_tol_public[f"{tol:g}"] = _strip_private_raw(ag)

                span_overlap = compute_span_overlap_fraction(
                    o_cold.spans,
                    p_cold.spans,
                    original_status=o_cold.status,
                    proxy_status=p_cold.status,
                )

                rec_rows.append({
                    "alias": rec.alias,
                    "media": {
                        "original": orig_probe.to_public_dict(),
                        "proxy": proxy_probe.to_public_dict(),
                        "checks": media_checks,
                    },
                    "timing": {
                        "original": orig_timing,
                        "proxy": prox_timing,
                        "speedups": speedups,
                    },
                    "detection": {
                        "original": {
                            "status": o_cold.status,
                            "camera": o_cold.camera,
                            "event_count": len(o_cold.events),
                            "span_count": len(o_cold.spans),
                            "deterministic_across_runs": _deterministic_check(o_cold, o_reuses),
                            "error_summary": o_cold.error_summary,
                        },
                        "proxy": {
                            "status": p_cold.status,
                            "camera": p_cold.camera,
                            "event_count": len(p_cold.events),
                            "span_count": len(p_cold.spans),
                            "deterministic_across_runs": _deterministic_check(p_cold, p_reuses),
                            "error_summary": p_cold.error_summary,
                        },
                    },
                    "agreement": {
                        "status_match": o_cold.status == p_cold.status,
                        "camera_match": o_cold.camera == p_cold.camera,
                        "span_overlap_fraction": span_overlap,
                        "primary": by_tol_public[f"{primary_tolerance_s:g}"],
                        "by_tolerance": by_tol_public,
                    },
                })

            label_eval = None
            if label_data is not None:
                label_eval = run_sanitized_label_scorer(
                    label_data,
                    orig_cold,
                    proxy_cold_by_id,
                    alias_by_id,
                    tolerance=label_tolerance_s,
                    ablation=label_ablation,
                    profile_name=profile.name,
                )

            profile_reports[profile.name] = {
                "profile": asdict(profile),
                "aggregate": _aggregate_profile_rows(
                    rec_rows,
                    raw_agreement_by_tol,
                    primary_tolerance_s=primary_tolerance_s,
                    label_eval=label_eval,
                ),
                "recordings": rec_rows,
            }

    return {
        "schema": SCHEMA_VERSION,
        "config": {
            "profiles": [asdict(p) for p in profiles],
            "primary_tolerance_s": primary_tolerance_s,
            "tolerances_s": list(all_tolerances),
            "reuse_runs": reuse_runs,
            "global_camera": global_camera,
            "standard_decode": standard_decode,
            "seconds_limit": seconds,
            "calibration_breakdown_enabled": measure_calibration,
            "reuse_existing_proxies": reuse_existing_proxies,
            "label_scorer_enabled": label_data is not None,
            "label_tolerance_s": label_tolerance_s if label_data is not None else None,
            "label_ablation": label_ablation if label_data is not None else None,
            "platform": sys.platform,
            "assets_fingerprint_sha256": assets_fingerprint(assets),
        },
        "recording_count": len(recordings),
        "profiles": profile_reports,
    }


def _sum_optional(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    if len(present) != len(values) or not present:
        return None
    return round(sum(present), 6)


def _aggregate_profile_rows(
    rec_rows: list[dict[str, Any]],
    raw_agreement_by_tol: dict[float, list[dict[str, Any]]],
    *,
    primary_tolerance_s: float,
    label_eval: dict[str, Any] | None,
) -> dict[str, Any]:
    orig_cold_total = _sum_optional([r["timing"]["original"]["cold_wall_s"] for r in rec_rows])
    orig_reuse_total = _sum_optional([r["timing"]["original"]["reuse_median_wall_s"] for r in rec_rows])
    orig_cal_total = _sum_optional([r["timing"]["original"]["calibration_wall_s"] for r in rec_rows])

    prox_create_total = _sum_optional([r["timing"]["proxy"].get("creation_wall_s") for r in rec_rows])
    prox_cold_total = _sum_optional([r["timing"]["proxy"]["cold_wall_s"] for r in rec_rows])
    prox_cold_e2e_total = _sum_optional([r["timing"]["proxy"].get("cold_total_wall_s") for r in rec_rows])
    prox_reuse_total = _sum_optional([r["timing"]["proxy"]["reuse_median_wall_s"] for r in rec_rows])
    prox_cal_total = _sum_optional([r["timing"]["proxy"]["calibration_wall_s"] for r in rec_rows])

    total_orig_bytes = sum(r["media"]["original"]["size_bytes"] for r in rec_rows)
    total_prox_bytes = sum(r["media"]["proxy"]["size_bytes"] for r in rec_rows)

    by_tol_agg: dict[str, dict[str, Any]] = {}
    for tol, rows in raw_agreement_by_tol.items():
        m = sum(r["original_count"] for r in rows)
        n = sum(r["proxy_count"] for r in rows)
        k = sum(r["matched_count"] for r in rows)
        union = m + n - k
        all_abs = [v for r in rows for v in r["_raw_abs_deltas"]]
        all_signed = [v for r in rows for v in r["_raw_signed_deltas"]]
        by_tol_agg[f"{tol:g}"] = {
            "tolerance_s": tol,
            "original_count": m,
            "proxy_count": n,
            "matched_count": k,
            "original_only_count": m - k,
            "proxy_only_count": n - k,
            "recall_vs_original": round(k / m, 6) if m else None,
            "precision_vs_original": round(k / n, 6) if n else None,
            "f1_vs_original": round((2 * k) / (m + n), 6) if (m + n) else 1.0,
            "jaccard": round(k / union, 6) if union else 1.0,
            "abs_delta_s": _distribution_stats(all_abs),
            "signed_delta_s": _signed_distribution_stats(all_signed),
        }

    span_overlaps = [
        r["agreement"]["span_overlap_fraction"]
        for r in rec_rows
        if r["agreement"]["span_overlap_fraction"] is not None
    ]
    av_syncs = [
        r["media"]["checks"]["av_sync_delta_s"]
        for r in rec_rows
        if r["media"]["checks"]["av_sync_delta_s"] is not None
    ]
    dur_deltas = [abs(r["media"]["checks"]["duration_delta_s"]) for r in rec_rows]

    return {
        "timing": {
            "total_original_cold_wall_s": orig_cold_total,
            "total_original_reuse_wall_s": orig_reuse_total,
            "total_original_calibration_wall_s": orig_cal_total,
            "total_proxy_creation_wall_s": prox_create_total,
            "total_proxy_cold_wall_s": prox_cold_total,
            "total_proxy_cold_end_to_end_wall_s": prox_cold_e2e_total,
            "total_proxy_reuse_wall_s": prox_reuse_total,
            "total_proxy_calibration_wall_s": prox_cal_total,
            "speedups": {
                "cold_end_to_end": _safe_ratio(orig_cold_total, prox_cold_e2e_total),
                "cold_scan_only": _safe_ratio(orig_cold_total, prox_cold_total),
                "reuse_vs_original_cold": _safe_ratio(orig_cold_total, prox_reuse_total),
                "reuse_vs_original_reuse": _safe_ratio(orig_reuse_total, prox_reuse_total),
                "calibration": _safe_ratio(orig_cal_total, prox_cal_total),
            },
        },
        "storage": {
            "total_original_bytes": total_orig_bytes,
            "total_proxy_bytes": total_prox_bytes,
            "overall_size_ratio": _safe_ratio(float(total_prox_bytes), float(total_orig_bytes)),
            "total_bytes_saved": total_orig_bytes - total_prox_bytes,
        },
        "media_checks": {
            "all_audio_preserved": all(r["media"]["checks"]["audio_preserved"] for r in rec_rows),
            "all_orientation_preserved": all(
                r["media"]["checks"]["orientation_preserved"] for r in rec_rows
            ),
            "max_abs_duration_delta_s": round(max(dur_deltas), 4) if dur_deltas else None,
            "max_av_sync_delta_s": round(max(av_syncs), 4) if av_syncs else None,
        },
        "agreement": {
            "status_matches": sum(1 for r in rec_rows if r["agreement"]["status_match"]),
            "camera_matches": sum(1 for r in rec_rows if r["agreement"]["camera_match"]),
            "recording_count": len(rec_rows),
            "mean_span_overlap_fraction": (
                round(statistics.mean(span_overlaps), 6) if span_overlaps else None
            ),
            "primary": by_tol_agg[f"{primary_tolerance_s:g}"],
            "by_tolerance": by_tol_agg,
        },
        "label_scorer": label_eval,
    }


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------

def resolve_profiles(args: argparse.Namespace) -> list[ProxyProfile]:
    profiles: list[ProxyProfile] = []
    for name in args.profiles:
        if name not in BUILTIN_PROFILES:
            raise ValueError(f"Unknown proxy profile: {name}")
        base = BUILTIN_PROFILES[name]
        overrides: dict[str, Any] = {"encoder": args.encoder}
        if args.fps is not None:
            overrides["fps"] = args.fps
        if args.gop is not None:
            overrides["gop"] = args.gop
        if args.crf is not None:
            overrides["crf"] = args.crf
        if args.vt_quality is not None:
            overrides["vt_quality"] = args.vt_quality
        if args.audio_bitrate is not None:
            overrides["audio_bitrate"] = args.audio_bitrate
        if args.audio_rate is not None:
            overrides["audio_sample_rate"] = args.audio_rate
        profiles.append(replace(base, **overrides))
    return profiles


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("videos", nargs="*", type=Path, help="Local source video files")
    parser.add_argument(
        "--manifest",
        type=Path,
        help="Private JSON manifest mapping recording IDs to local video paths",
    )
    parser.add_argument(
        "--assets",
        required=True,
        type=Path,
        help="Detector asset bundle directory (camera_references.npz, crossing_model.npz)",
    )
    parser.add_argument(
        "--profiles",
        nargs="+",
        default=["320p-15fps"],
        choices=tuple(BUILTIN_PROFILES),
        help="One or more built-in detection proxy profiles to benchmark",
    )
    parser.add_argument(
        "--encoder",
        default="auto",
        choices=("auto", "h264_videotoolbox", "libx264"),
        help="Video encoder for proxy creation (default: auto = VideoToolbox on macOS with libx264 fallback)",
    )
    parser.add_argument("--fps", type=float, help="Override proxy frame rate (default: 15)")
    parser.add_argument("--gop", type=int, help="Override proxy GOP / keyframe interval in frames (default: 30)")
    parser.add_argument("--crf", type=int, help="Override libx264 CRF")
    parser.add_argument("--vt-quality", type=int, help="Override h264_videotoolbox -q:v quality (0-100)")
    parser.add_argument("--audio-bitrate", help="Override proxy AAC audio bitrate (default: 64k)")
    parser.add_argument("--audio-rate", type=int, help="Override proxy audio sample rate in Hz (default: 24000)")
    parser.add_argument(
        "--reuse-runs",
        type=int,
        default=1,
        help="Number of repeated detector CLI reuse runs per asset (default: 1)",
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=1.0,
        help="Primary one-to-one timestamp matching tolerance in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--tolerances",
        nargs="+",
        type=float,
        default=list(DEFAULT_TOLERANCES),
        help="All timestamp matching tolerances in seconds",
    )
    parser.add_argument(
        "--seconds",
        type=float,
        help="Optional duration cap in seconds applied consistently to proxy creation and detector CLI",
    )
    parser.add_argument(
        "--global-camera",
        action="store_true",
        help="Pass --global-camera to the Mac detector CLI",
    )
    parser.add_argument(
        "--standard-decode",
        action="store_true",
        help="Pass --standard-decode to the Mac detector CLI",
    )
    parser.add_argument(
        "--skip-calibration-breakdown",
        action="store_true",
        help="Skip isolated calibration-only timing breakdown (full CLI runs still include calibration)",
    )
    parser.add_argument(
        "--labels",
        type=Path,
        help="Optional private triage labels JSON for benchmark_session_calibration.py scoring",
    )
    parser.add_argument(
        "--label-tolerance",
        type=float,
        default=1.0,
        choices=(0.5, 1.0, 1.5, 2.0),
        help="Tolerance passed to benchmark_session_calibration.py (default: 1.0)",
    )
    parser.add_argument(
        "--label-ablation",
        choices=("no-filter", "blackout", "background", "foreground"),
        help="Optional occlusion ablation mode for benchmark_session_calibration.py",
    )
    parser.add_argument(
        "--proxy-cache-dir",
        type=Path,
        help="Optional private directory to store generated proxies (ephemeral temp dir if omitted)",
    )
    parser.add_argument(
        "--reuse-existing-proxies",
        action="store_true",
        help="Reuse existing proxies found in --proxy-cache-dir instead of recreating them",
    )
    parser.add_argument(
        "--scorer-artifacts-dir",
        type=Path,
        help="Optional private directory to keep raw <recording_id>.json outputs for manual label scoring",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Optional path to write the sanitized JSON benchmark report",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--mac-agent-dir", type=Path, default=DEFAULT_MAC_AGENT_DIR)
    parser.add_argument("--verbose", action="store_true", help="Print anonymized progress to stderr")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.reuse_runs < 0:
        parser.error("--reuse-runs must be >= 0")
    if args.tolerance <= 0 or any(t <= 0 for t in args.tolerances):
        parser.error("tolerances must be > 0")
    if args.seconds is not None and args.seconds < 0.5:
        parser.error("--seconds must be >= 0.5")

    recordings = load_recordings(args.videos, args.manifest)
    profiles = resolve_profiles(args)
    report = run_benchmark(
        recordings,
        args.assets,
        profiles,
        mac_agent_dir=args.mac_agent_dir,
        ffmpeg=args.ffmpeg,
        ffprobe=args.ffprobe,
        seconds=args.seconds,
        global_camera=args.global_camera,
        standard_decode=args.standard_decode,
        reuse_runs=args.reuse_runs,
        primary_tolerance_s=args.tolerance,
        tolerances_s=tuple(args.tolerances),
        measure_calibration=not args.skip_calibration_breakdown,
        labels_path=args.labels,
        label_tolerance_s=args.label_tolerance,
        label_ablation=args.label_ablation,
        proxy_cache_dir=args.proxy_cache_dir,
        reuse_existing_proxies=args.reuse_existing_proxies,
        scorer_artifacts_dir=args.scorer_artifacts_dir,
        verbose=args.verbose,
    )
    rendered = json.dumps(report, indent=2, allow_nan=False)
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
