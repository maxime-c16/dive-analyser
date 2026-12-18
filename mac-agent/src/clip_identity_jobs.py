"""Lowest-priority Mac-agent job: one diver appearance vector per triage candidate.

Opt-in by assets: nothing is polled unless ``person.onnx`` and
``clip_reid.onnx`` are installed under ``~/.diveanalyzer/diver-identity/``
(and onnxruntime is importable). For each leased candidate the worker cuts
the source window from 8 s before to 2.5 s after the detector time (stream
copy, from the retained local original when the media loop still holds it,
otherwise by HTTP range from the presigned URL), runs
``python -m src.diver_identity`` under ``nice`` with a time bound, and posts
the result. Where dives of each recording end relative to the detector time
is learned from the clips already seen (``fall-ends.json`` beside the models). A candidate without usable crops is reported too, so it is not
leased again. Temporary files are always removed; failures only log.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import shutil
import signal
import sys
from pathlib import Path
from typing import Any

from .clip_cut_jobs import _format_if_match_header, sanitize_cut_error
from .session_source import PreviewSource
from .sync_client import SyncHTTPError

logger = logging.getLogger(__name__)

MODEL = "clip-reid-b16-v1"
ASSET_FILES = ("person.onnx", "clip_reid.onnx")
PRE_S = 8.0
POST_S = 2.5
CUT_TIMEOUT_S = 180
EXTRACT_TIMEOUT_S = 300
NICE = 10
# Unconstrained fall ends of clips already seen, per recording: the extractor
# learns where in the window a recording's dives end (see diver_identity).
FALL_ENDS_FILE = "fall-ends.json"
KEEP_RECORDINGS = 200
KEEP_ENDS = 40


def _load_fall_ends(assets: Path) -> dict[str, list[float]]:
    try:
        data = json.loads((assets / FALL_ENDS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): [float(v) for v in vals if isinstance(v, (int, float))]
            for k, vals in data.items() if isinstance(vals, list)}


def _record_fall_end(assets: Path, video_id, fall_end) -> None:
    if video_id is None or not isinstance(fall_end, (int, float)):
        return
    data = _load_fall_ends(assets)
    key = str(video_id)
    ends = data.pop(key, [])  # re-inserted last: the most recent recordings are kept
    data[key] = (ends + [round(float(fall_end), 3)])[-KEEP_ENDS:]
    for old in list(data)[:-KEEP_RECORDINGS]:
        del data[old]
    tmp = assets / f".{FALL_ENDS_FILE}.tmp"
    try:
        tmp.write_text(json.dumps(data))
        tmp.replace(assets / FALL_ENDS_FILE)
    except OSError:
        tmp.unlink(missing_ok=True)


_digests: dict[tuple, str] = {}


def assets_digest(directory: Path) -> str:
    """Names the installed model files, so the backend gives work only to workers holding the same export."""
    stats = tuple((name, (directory / name).stat().st_size, (directory / name).stat().st_mtime_ns) for name in ASSET_FILES)
    if stats not in _digests:
        digest = hashlib.sha256()
        for name in ASSET_FILES:
            with (directory / name).open("rb") as handle:
                while chunk := handle.read(1 << 20):
                    digest.update(chunk)
        _digests.clear()
        _digests[stats] = digest.hexdigest()
    return _digests[stats]


def identity_assets(root: Path | None = None) -> Path | None:
    """The model directory when both ONNX files are installed and onnxruntime is available."""
    directory = root or Path.home() / ".diveanalyzer" / "diver-identity"
    if not all((directory / name).is_file() for name in ASSET_FILES):
        return None
    if importlib.util.find_spec("onnxruntime") is None:
        return None
    return directory


def window_bounds(detection_s: float, duration_s: float | None) -> tuple[float, float, float]:
    """(start, length, post): the cut and how long it runs after the detector time."""
    end = detection_s + POST_S
    if duration_s is not None and duration_s > 0:
        end = min(end, duration_s)
    start = max(0.0, detection_s - PRE_S)
    if end - start < 1.0:
        raise ValueError("Candidate window too short")
    return start, end - start, max(0.0, end - detection_s)


def build_window_command(*, ffmpeg_path: str, source: str, start_s: float, length_s: float, out_path: Path,
                         source_etag: str | None = None) -> list[str]:
    """Stream-copy cut with input seeking (HTTP range reads of only the window)."""
    if_match = _format_if_match_header(source_etag)
    return [
        "nice", "-n", str(NICE), ffmpeg_path, "-nostdin", "-v", "error", "-y",
        *(["-headers", if_match] if if_match else []),
        "-ss", f"{start_s:.3f}", "-i", source, "-t", f"{length_s:.3f}",
        "-map", "0:v:0", "-c", "copy", "-avoid_negative_ts", "make_zero",
        str(out_path),
    ]


async def _run(cmd: list[str], timeout: float, cwd: Path | None = None) -> tuple[int, bytes, bytes]:
    process = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True,
    )
    try:
        async with asyncio.timeout(timeout):
            out, err = await process.communicate()
    finally:
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
    return process.returncode, out, err


async def cut_window(ffmpeg_path: str, source: str, job: dict[str, Any], out_path: Path,
                     source_etag: str | None) -> float:
    """Write the candidate window to ``out_path``; returns the seconds kept after the detector time."""
    duration = job.get("duration_s")
    start, length, post = window_bounds(float(job["detection_s"]), float(duration) if duration is not None else None)
    cmd = build_window_command(ffmpeg_path=ffmpeg_path, source=source, start_s=start, length_s=length,
                               out_path=out_path, source_etag=source_etag)
    code, _, err = await _run(cmd, CUT_TIMEOUT_S)
    if code != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        raise RuntimeError(sanitize_cut_error(err.decode("utf-8", "replace") or f"ffmpeg exit {code}", source))
    return post


async def extract_identity(config, window: Path, post: float, assets: Path, earlier=()) -> dict[str, Any]:
    """Run the extractor in a niced child process; its memory is freed after each clip."""
    cmd = [
        "nice", "-n", str(NICE), sys.executable, "-m", "src.diver_identity", str(window),
        "--models", str(assets), "--post", f"{post:.3f}",
        # One token: a leading negative value must not read as an option.
        "--earlier-ends=" + ",".join(f"{e:.3f}" for e in earlier),
        "--ffmpeg", config.media.ffmpeg_path, "--ffprobe", config.media.ffprobe_path,
    ]
    code, out, _ = await _run(cmd, EXTRACT_TIMEOUT_S, cwd=Path(__file__).resolve().parents[1])
    if code != 0:
        raise RuntimeError(f"Diver identity extractor exit {code}")
    lines = out.decode("utf-8", "replace").strip().splitlines()
    if not lines:
        raise RuntimeError("Diver identity extractor printed nothing")
    return json.loads(lines[-1])


def result_payload(agent_id: str, job: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    crops = int(found.get("crops") or 0)
    vector = found.get("vector") if crops >= 3 else None
    conf = found.get("subject_conf")
    return {
        "agent_id": agent_id,
        "lease": job["lease"],
        "model": MODEL,
        "source_etag": job.get("source_etag"),
        "detection_s": float(job["detection_s"]),
        "crops": crops,
        "doubt": bool(found.get("doubt")),
        "subject_conf": None if conf is None else float(conf),
        "ambiguous": bool(found.get("ambiguous")),
        "vector": vector,
    }


class SourceUnavailable(RuntimeError):
    """The recording could not be read. Says nothing about the clip, so nothing is reported."""


async def _identify(config, job: dict[str, Any], work: Path, assets: Path, previews: PreviewSource | None):
    window = work / "window.mp4"
    local = previews.lookup(job) if previews else None
    try:
        if local is None:
            raise FileNotFoundError
        post = await cut_window(config.media.ffmpeg_path, str(local), job, window, None)
    except (OSError, RuntimeError):
        if local is not None and previews is not None:
            previews.clear()  # a timer can reclaim the file between the lookup and FFmpeg
        window.unlink(missing_ok=True)
        try:
            post = await cut_window(
                config.media.ffmpeg_path, str(job["source_url"]), job, window, job.get("source_etag"))
        except (OSError, RuntimeError) as exc:
            raise SourceUnavailable(str(exc)) from exc
    earlier = _load_fall_ends(assets).get(str(job.get("video_id")), [])
    found = await extract_identity(config, window, post, assets, earlier)
    _record_fall_end(assets, job.get("video_id"), found.get("fall_end"))
    return found


async def process_clip_identity_once(
    config, sync_client, agent_id: str, previews: PreviewSource | None = None, assets: Path | None = None,
) -> int:
    """Lease, compute and report at most one candidate. Returns 1 when a result was accepted."""
    assets = assets or identity_assets()
    if assets is None:
        return 0
    jobs = await sync_client.next_clip_identity_jobs(
        agent_id, limit=1, model=MODEL, assets=await asyncio.to_thread(assets_digest, assets))
    processed = 0
    for job in jobs:
        try:
            candidate_id = int(job["candidate_id"])
            float(job["detection_s"])
            if not job.get("source_url") or not job.get("lease"):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        work = Path(config.media.temp_dir).expanduser() / f"clip-identity-{candidate_id}"
        shutil.rmtree(work, ignore_errors=True)
        try:
            work.mkdir(parents=True, exist_ok=True)
            try:
                found = await _identify(config, job, work, assets, previews)
            except asyncio.CancelledError:
                raise
            except SourceUnavailable as exc:
                # The lease lapses and the backend offers the clip again.
                logger.warning("Clip identity %s: source unavailable: %s", candidate_id,
                               sanitize_cut_error(str(exc), job.get("source_url")))
                continue
            except Exception as exc:
                # A crash or a broken model file says nothing about the clip: the backend
                # bounds the attempts and offers it again later.
                logger.warning("Clip identity %s failed: %s", candidate_id,
                               sanitize_cut_error(str(exc), job.get("source_url")))
                continue
            await sync_client.publish_clip_identity(candidate_id, result_payload(agent_id, job, found))
            processed += 1
            logger.info("Clip identity %s published (%s crops)", candidate_id, int(found.get("crops") or 0))
        except asyncio.CancelledError:
            raise
        except SyncHTTPError as exc:
            if exc.status_code == 409:
                logger.info("Clip identity %s discarded: lease or source changed", candidate_id)
            else:
                logger.warning("Clip identity %s upload failed: %s", candidate_id, exc)
        except Exception as exc:
            logger.warning("Clip identity %s failed: %s", candidate_id, sanitize_cut_error(str(exc), job.get("source_url")))
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return processed
