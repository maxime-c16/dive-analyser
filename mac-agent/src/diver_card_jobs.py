"""Mac-agent worker cutting one diver card per detected clip.

A card is the take-off crop of the diver (see `diver_card`). The reviewer
names a whole session from a board of cards instead of playing each clip.
Cards are disposable: a failure is logged and the job comes back later. A
window that cannot be decoded is published as kind "none" so it is not
retried on every poll.

The worker idles when the person model is absent, so a Mac without it keeps
rendering previews as before.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Any

from .clip_cut_jobs import _format_if_match_header, _terminate_proc, sanitize_cut_error
from .config import Config
from .sync_client import SyncClient, SyncHTTPError

logger = logging.getLogger(__name__)

DECODE_TIMEOUT_SECONDS = 120
FRAME_LONG_SIDE = 1920
MIN_FRAMES = 12


def model_path() -> Path:
    return Path.home() / ".diveanalyzer" / "personal-clip" / "person.onnx"


@lru_cache(maxsize=1)
def _detector(path: Path, _modified: int):
    from .personal_clip_features import PersonDetector

    return PersonDetector(path)


def window(detection_s: float) -> tuple[float, float, int]:
    """Decoded span around the detection: (start, duration, index of the detection frame)."""
    from .diver_card import AFTER_S, BEFORE_S, FPS

    start = max(0.0, float(detection_s) - BEFORE_S)
    return start, float(detection_s) + AFTER_S - start, round((float(detection_s) - start) * FPS)


def build_frames_command(
    *, ffmpeg_path: str, source_url: str, start_s: float, duration_s: float, out_dir: Path,
    source_etag: str | None = None, hwaccel: bool = True,
) -> list[str]:
    from .diver_card import FPS

    if_match = _format_if_match_header(source_etag)
    scale = (
        f"scale='if(gt(iw,ih),min({FRAME_LONG_SIDE},iw),-2)'"
        f":'if(gt(iw,ih),-2,min({FRAME_LONG_SIDE},ih))'"
    )
    return [
        ffmpeg_path, "-y", "-nostdin", "-v", "error",
        *(["-headers", if_match] if if_match else []),
        *(["-hwaccel", "videotoolbox"] if hwaccel else []),
        "-ss", f"{start_s:.3f}", "-t", f"{duration_s:.3f}", "-i", source_url,
        "-map", "0:v:0", "-an", "-vf", f"fps={FPS},{scale}", "-q:v", "3",
        str(out_dir / "%03d.jpg"),
    ]


async def _run(cmd: list[str], source_url: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=DECODE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        await _terminate_proc(proc)
        raise RuntimeError(f"Card decode timed out after {DECODE_TIMEOUT_SECONDS}s") from exc
    except asyncio.CancelledError:
        await _terminate_proc(proc)
        raise
    if proc.returncode != 0:
        raw = (stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(sanitize_cut_error(raw or f"ffmpeg exit {proc.returncode}", source_url))


async def decode_frames(ffmpeg_path: str, job: dict[str, Any], out_dir: Path) -> tuple[list[Path], int]:
    start, duration, hit = window(job["detection_s"])
    common = dict(
        ffmpeg_path=ffmpeg_path, source_url=str(job["source_url"]), start_s=start, duration_s=duration,
        out_dir=out_dir, source_etag=job.get("source_etag"),
    )
    try:
        await _run(build_frames_command(**common, hwaccel=True), common["source_url"])
    except RuntimeError as exc:
        logger.info("Diver card %s: hardware decode failed (%s); retrying in software", job["candidate_id"], exc)
        for stale in out_dir.glob("*.jpg"):
            stale.unlink()
        await _run(build_frames_command(**common, hwaccel=False), common["source_url"])
    return sorted(out_dir.glob("*.jpg")), hit


def make_card(paths: list[Path], hit: int, detect) -> dict[str, Any]:
    """Blocking: read the frames, find people, cut the card."""
    import cv2

    from .diver_card import build_card

    frames = [frame for frame in (cv2.imread(str(path)) for path in paths) if frame is not None]
    if len(frames) < MIN_FRAMES or len(frames) != len(paths):
        return {"kind": "none", "jpeg": None, "descriptor": None}
    return build_card(frames, detect(frames), hit)


async def process_diver_card_once(config: Config, sync_client: SyncClient, agent_id: str) -> int:
    """Cut and upload at most one card. Returns 1 when one was published."""
    model = model_path()
    if not model.is_file():
        return 0
    jobs = await sync_client.next_clip_card_jobs(agent_id, limit=1)
    processed = 0
    for job in jobs:
        candidate_id = int(job["candidate_id"])
        if not job.get("source_url"):
            continue
        out_dir = Path(config.media.temp_dir).expanduser() / f"diver-card-{candidate_id}"
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            try:
                paths, hit = await decode_frames(config.media.ffmpeg_path, job, out_dir)
            except RuntimeError as exc:
                logger.warning("Diver card %s: window not decodable (%s)", candidate_id, exc)
                paths, hit = [], 0
            detect = _detector(model, model.stat().st_mtime_ns)
            card = await asyncio.to_thread(make_card, paths, hit, detect)
            await sync_client.upload_clip_card(
                candidate_id=candidate_id,
                agent_id=agent_id,
                start_s=float(job["start_s"]),
                end_s=float(job["end_s"]),
                kind=card["kind"],
                jpeg_b64=base64.b64encode(card["jpeg"]).decode("ascii") if card["jpeg"] else None,
                descriptor=card["descriptor"],
            )
            processed += 1
            logger.info("Diver card %s published (%s)", candidate_id, card["kind"])
        except asyncio.CancelledError:
            raise
        except SyncHTTPError as exc:
            if exc.status_code == 409:
                logger.info("Diver card %s discarded: candidate window changed", candidate_id)
            else:
                logger.warning("Diver card %s upload failed: %s", candidate_id, exc)
        except Exception as exc:
            logger.warning("Diver card %s failed: %s", candidate_id, sanitize_cut_error(str(exc), job.get("source_url")))
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)
    return processed
