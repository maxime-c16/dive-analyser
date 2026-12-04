"""Score review previews for an explicitly installed personal profile."""

from __future__ import annotations

import asyncio
from contextlib import closing
from functools import lru_cache
import json
import logging
from pathlib import Path
import sqlite3
import subprocess
import time

logger = logging.getLogger(__name__)
MAX_OBSERVATIONS = 1000
MAX_UNSENT = 200
RECORDING_WINDOW = 128
MIN_RECORDING_OBSERVATIONS = 8
BATCH_SIZE = 24
RETRY_SECONDS = 60
_next_retry = 0.0


class PersonalQueueFull(RuntimeError):
    """Raised when unacknowledged personal suggestions reached the local disk bound."""


def _root() -> Path:
    return Path.home() / ".diveanalyzer" / "personal-clip"


def _profile_path() -> Path:
    return _root() / "profile.json"


@lru_cache(maxsize=1)
def _load_profile(path: Path, _modified: int):
    import numpy as np

    from .personal_clip_features import PALETTE_SIZE, PersonDetector

    with path.open() as handle:
        raw = json.load(handle)
    if raw.get("version") != 1:
        raise ValueError("Unsupported personal clip profile")
    arrays = tuple(np.asarray(raw[k], dtype=float) for k in ("fill", "center", "scale", "weights"))
    if any(v.shape != (PALETTE_SIZE * 2,) or not np.isfinite(v).all() for v in arrays):
        raise ValueError("Invalid personal clip profile")
    fill, center, scale, weights = arrays
    threshold, intercept = float(raw["threshold"]), float(raw["intercept"])
    if (scale <= 0).any() or not (0 < threshold <= 1) or not np.isfinite(intercept):
        raise ValueError("Invalid personal clip calibration")
    detect = PersonDetector(path.parent / "person.onnx")
    return fill, center, scale, weights, intercept, threshold, detect


def _preview_frames(ffmpeg: str, preview: Path, offset: float):
    import cv2
    import numpy as np

    if offset < 0:
        return []
    decoded = subprocess.run(
        [
            ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-threads", "1", "-ss", str(offset), "-i", str(preview), "-an",
            "-t", "3.4", "-frames:v", "34", "-filter_threads", "1",
            "-vf", "fps=10,scale=640:640:force_original_aspect_ratio=decrease",
            "-threads", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "5", "pipe:1",
        ],
        capture_output=True, timeout=30, check=True,
    ).stdout
    frames = []
    for part in decoded.split(b"\xff\xd9"):
        if part:
            frame = cv2.imdecode(np.frombuffer(part + b"\xff\xd9", np.uint8), 1)
            if frame is not None:
                frames.append(frame)
    return frames


def _connect(path: Path):
    db = sqlite3.connect(path)
    db.execute("""
        CREATE TABLE IF NOT EXISTS observation (
           id INTEGER PRIMARY KEY, video INTEGER NOT NULL, candidate TEXT NOT NULL,
           features TEXT NOT NULL, score REAL, sent INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS observation_video ON observation(video, id)")
    return db


def _describe(frames, detect):
    from .personal_clip_features import describe

    return describe(frames, detect)


def _unsent_count_in(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT COUNT(*) FROM observation WHERE sent=0 AND score IS NOT NULL").fetchone()[0])


def _unsent_count() -> int:
    path = _root() / "observations.sqlite3"
    if not _profile_path().is_file() or not path.is_file():
        return 0
    with closing(_connect(path)) as db:
        return _unsent_count_in(db)


async def personal_queue_full() -> bool:
    if not _profile_path().is_file():
        return False
    return await asyncio.to_thread(_unsent_count) >= MAX_UNSENT


def _observe(ffmpeg: str, preview: Path, candidate: dict) -> None:
    import numpy as np

    path = _profile_path()
    if not path.is_file():
        return
    if _unsent_count() >= MAX_UNSENT:
        raise PersonalQueueFull("Personal suggestion queue reached capacity")
    fill, center, scale, weights, intercept, threshold, detect = _load_profile(path, path.stat().st_mtime_ns)
    frames = _preview_frames(ffmpeg, preview, candidate["detection_s"] - candidate["start_s"] - 3)
    vector = _describe(frames, detect)
    if vector is None:
        return
    values = [float(value) if np.isfinite(value) else None for value in vector]
    candidate_json = json.dumps(candidate, separators=(",", ":"), allow_nan=False)
    with closing(_connect(path.parent / "observations.sqlite3")) as db, db:
        if _unsent_count_in(db) >= MAX_UNSENT:
            raise PersonalQueueFull("Personal suggestion queue reached capacity")
        db.execute("""
            INSERT INTO observation (id, video, candidate, features) VALUES (?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET candidate=excluded.candidate, features=excluded.features,
                score=NULL, sent=0
            WHERE observation.candidate!=excluded.candidate
        """, (candidate["id"], candidate["video_id"], candidate_json, json.dumps(values)))
        db.execute("""
            DELETE FROM observation WHERE id IN (
                SELECT id FROM observation WHERE sent=1 OR score IS NULL ORDER BY id DESC LIMIT -1 OFFSET ?
            )
        """, (MAX_OBSERVATIONS,))
        rows = db.execute("""
            SELECT id, features, sent FROM observation WHERE video=?
            ORDER BY id DESC LIMIT ?
        """, (candidate["video_id"], RECORDING_WINDOW)).fetchall()
        if len(rows) < MIN_RECORDING_OBSERVATIONS:
            return
        vectors = np.array([json.loads(row[1]) for row in rows], dtype=float)
        median = np.ma.median(np.ma.masked_invalid(vectors), axis=0).filled(np.nan)
        relative = np.concatenate((vectors, vectors - median), axis=1)
        relative = np.where(np.isfinite(relative), relative, fill)
        logits = ((relative - center) / scale) @ weights + intercept
        scores = 1 / (1 + np.exp(-np.clip(logits, -50, 50)))
        db.executemany("UPDATE observation SET score=? WHERE id=? AND sent=0 AND score IS NULL", [
            (float(score), row[0]) for row, score in zip(rows, scores) if score >= threshold
        ])


def _unsent() -> list[dict]:
    root = _root()
    path = root / "observations.sqlite3"
    if not _profile_path().is_file() or not path.is_file():
        return []
    with closing(_connect(path)) as db:
        return [
            json.loads(row[0]) for row in db.execute("""
                SELECT candidate FROM observation WHERE sent=0 AND score IS NOT NULL
                ORDER BY score DESC, id LIMIT ?
            """, (BATCH_SIZE,))
        ]


def _mark_sent(items: list[dict]) -> None:
    with closing(_connect(_root() / "observations.sqlite3")) as db, db:
        db.executemany(
            "UPDATE observation SET sent=1 WHERE id=? AND candidate=?",
            [(item["id"], json.dumps(item, separators=(",", ":"), allow_nan=False)) for item in items],
        )


async def flush_personal_suggestions(sync_client, agent_id: str) -> None:
    global _next_retry
    if not _profile_path().is_file() or time.monotonic() < _next_retry:
        return
    try:
        items = await asyncio.to_thread(_unsent)
        if items:
            await sync_client.publish_personal_clip_suggestions(agent_id, items)
            await asyncio.to_thread(_mark_sent, items)
    except Exception as exc:
        _next_retry = time.monotonic() + RETRY_SECONDS
        logger.warning("Personal preview result delivery will retry (%s)", type(exc).__name__)


async def observe_personal_preview(ffmpeg: str, preview: Path, job: dict) -> None:
    if "personal" not in job or not _profile_path().is_file():
        return
    try:
        await asyncio.to_thread(_observe, ffmpeg, preview, job["personal"])
    except PersonalQueueFull:
        raise
    except Exception as exc:
        logger.warning("Personal preview analysis skipped (%s)", type(exc).__name__)
