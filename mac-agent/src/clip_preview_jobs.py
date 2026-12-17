"""Mac-agent worker rendering small review previews for pending clip candidates.

Triage on a phone used to seek the 1080p60 10-bit HEVC session original on
B2, so every clip switch or loop restart stalled. Each preview is the
candidate window as a 540p60 H.264 MP4 capped near 1 Mbit/s with a keyframe
every second: about 0.7 MB, so a phone on a metro link downloads clips
faster than the reviewer decides them (720p at 4 Mbit/s could not keep up),
and triage plays it from a local copy. Rendered with VideoToolbox decoding. Previews
are disposable (the backend keeps no state for them), so failures are only
logged and the job comes back on a later poll.

Resize HDR at source precision before the same SDR conversion as published
clips. This keeps the floating-point tone map at preview resolution.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import Any

from .clip_cut_jobs import (
    _format_if_match_header,
    _probe_clip_source,
    _terminate_proc,
    sanitize_cut_error,
    validate_cut_window,
)
from .config import Config
from .package_encoder import HDR_TRANSFERS, SETPARAMS_BT709, TONEMAP_FILTERS
from .session_source import PreviewSource
from .sync_client import SyncClient, SyncHTTPError

logger = logging.getLogger(__name__)

PREVIEW_TIMEOUT_SECONDS = 180
PREVIEW_MAX_BYTES = 40 * 1024 * 1024  # Matches backend MAX_PREVIEW_BYTES
PREVIEW_LONG_SIDE = 960  # 540p either orientation
# Rendition this agent produces; the server only hands re-renders of older
# previews to agents that declare the current one.
PREVIEW_VERSION = 3
PREVIEW_MAX_FPS = 60
PREVIEW_BATCH = 4  # API maximum
PREVIEW_WORKERS = 2  # bounded FFmpeg processes and server upload slots


def build_preview_ffmpeg_command(
    *,
    ffmpeg_path: str,
    source_url: str,
    start_s: float,
    end_s: float,
    out_path: Path,
    source_etag: str | None = None,
    audio_stream: str | None = "0:a:0?",
    hwaccel: bool = True,
    color_transfer: str | None = None,
) -> list[str]:
    start, end = validate_cut_window(start_s, end_s)
    header_args: list[str] = []
    if_match = _format_if_match_header(source_etag)
    if if_match:
        header_args = ["-headers", if_match]
    # Fit inside 540x960 whatever the orientation (autorotate runs first,
    # so iw/ih are display dimensions); never upscale.
    scale = (
        f"scale='if(gt(iw,ih),min({PREVIEW_LONG_SIDE},iw),-2)'"
        f":'if(gt(iw,ih),-2,min({PREVIEW_LONG_SIDE},ih))'"
    )
    filters = [f"fps='min(source_fps,{PREVIEW_MAX_FPS})'"]
    if color_transfer in HDR_TRANSFERS:
        filters.extend([scale, "format=yuv420p10le", *TONEMAP_FILTERS])
    else:
        filters.append(scale + ":out_color_matrix=bt709:out_range=tv")
    filters.extend(["format=yuv420p", SETPARAMS_BT709])
    return [
        ffmpeg_path,
        "-y",
        "-nostdin",
        "-v",
        "error",
        *header_args,
        *(["-hwaccel", "videotoolbox"] if hwaccel else []),
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{end - start:.3f}",
        "-i",
        source_url,
        "-map",
        "0:v:0",
        *(["-map", audio_stream] if audio_stream is not None else []),
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-vf",
        ",".join(filters),
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-profile:v",
        "main",
        "-preset",
        "veryfast",
        "-crf",
        "28",
        "-maxrate",
        "1200k",
        "-bufsize",
        "2400k",
        "-force_key_frames",
        "expr:gte(t,n_forced*1)",
        "-sc_threshold",
        "0",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
        "-movflags",
        "+faststart",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
        str(out_path),
    ]


async def _render(cmd: list[str], out_path: Path, source_url: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=PREVIEW_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        await _terminate_proc(proc)
        raise RuntimeError(f"Preview render timed out after {PREVIEW_TIMEOUT_SECONDS}s") from exc
    except asyncio.CancelledError:
        await _terminate_proc(proc)
        raise
    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        raw = (stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(sanitize_cut_error(raw or f"ffmpeg exit {proc.returncode}", source_url))


async def render_preview(
    *,
    ffmpeg_path: str,
    job: dict[str, Any],
    out_dir: Path,
    ffprobe_path: str = "ffprobe",
) -> Path:
    source_url = str(job["source_url"])
    out_path = out_dir / "preview.mp4"
    transfer, audio_stream = await _probe_clip_source(ffprobe_path, source_url, job.get("source_etag"))
    common = dict(
        ffmpeg_path=ffmpeg_path,
        source_url=source_url,
        start_s=job["start_s"],
        end_s=job["end_s"],
        out_path=out_path,
        source_etag=job.get("source_etag"),
        audio_stream=audio_stream,
        color_transfer=transfer,
    )
    try:
        await _render(build_preview_ffmpeg_command(**common, hwaccel=True), out_path, source_url)
    except RuntimeError as exc:
        # VideoToolbox can refuse unusual streams; software decode is slower but works.
        logger.info("Preview %s: hardware decode failed (%s); retrying in software", job["candidate_id"], exc)
        out_path.unlink(missing_ok=True)
        await _render(build_preview_ffmpeg_command(**common, hwaccel=False), out_path, source_url)
    if out_path.stat().st_size > PREVIEW_MAX_BYTES:
        raise RuntimeError("Preview larger than upload limit")
    return out_path


async def process_clip_preview_once(
    config: Config, sync_client: SyncClient, agent_id: str, previews: PreviewSource | None = None,
) -> int:
    """Publish a bounded batch, returning the number of successful uploads."""
    from .personal_clip_jobs import (
        PersonalQueueFull,
        flush_personal_suggestions,
        observe_personal_preview,
        personal_queue_full,
    )

    await flush_personal_suggestions(sync_client, agent_id)
    jobs = await sync_client.next_clip_preview_jobs(agent_id, limit=PREVIEW_BATCH, preview_version=PREVIEW_VERSION)
    # Personal inference and its SQLite queue share a model. Only rendering
    # and uploading can overlap. A failed window must not cancel its peers.
    personal = asyncio.Lock()
    slots = asyncio.Semaphore(PREVIEW_WORKERS)

    async def publish(job):
        async with slots:
            return await render_and_upload(job)

    async def render_and_upload(job):
        candidate_id = int(job["candidate_id"])
        if not job.get("source_url"):
            return 0
        out_dir = Path(config.media.temp_dir).expanduser() / f"clip-preview-{candidate_id}"
        try:
            if "personal" in job and await personal_queue_full(job.get("personal_target")):
                raise PersonalQueueFull("Personal suggestion queue reached capacity")
            shutil.rmtree(out_dir, ignore_errors=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            local = previews.lookup(job) if previews else None
            render_job = dict(job, source_url=str(local), source_etag=None) if local else job
            try:
                path = await render_preview(
                    ffmpeg_path=config.media.ffmpeg_path, ffprobe_path=config.media.ffprobe_path,
                    job=render_job, out_dir=out_dir,
                )
            except (OSError, RuntimeError):
                if not local:
                    raise
                # A timer can reclaim the file between the probe and FFmpeg.
                if previews.lookup(job) == local:
                    previews.clear()
                path = await render_preview(
                    ffmpeg_path=config.media.ffmpeg_path, ffprobe_path=config.media.ffprobe_path,
                    job=job, out_dir=out_dir,
                )
            async with personal:
                await observe_personal_preview(config.media.ffmpeg_path, path, job)
            await sync_client.upload_clip_preview(
                candidate_id=candidate_id,
                agent_id=agent_id,
                start_s=float(job["start_s"]),
                end_s=float(job["end_s"]),
                mp4_path=str(path),
                lease=job.get("lease"),
            )
            logger.info("Clip preview %s published (%s bytes)", candidate_id, path.stat().st_size)
            return 1
        except asyncio.CancelledError:
            raise
        except PersonalQueueFull:
            logger.warning("Clip preview %s deferred: personal suggestion queue full", candidate_id)
        except SyncHTTPError as exc:
            if exc.status_code == 409:
                logger.info("Clip preview %s discarded: candidate window changed", candidate_id)
            else:
                logger.warning("Clip preview %s upload failed: %s", candidate_id, exc)
        except Exception as exc:
            logger.warning("Clip preview %s failed: %s", candidate_id, sanitize_cut_error(str(exc), job.get("source_url")))
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)
        return 0

    # Ignore duplicates defensively: each candidate owns a single work directory.
    unique = {int(job["candidate_id"]): job for job in jobs}
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(publish(job)) for job in unique.values()]
    processed = sum(task.result() for task in tasks)
    if processed:
        await flush_personal_suggestions(sync_client, agent_id)
    return processed
