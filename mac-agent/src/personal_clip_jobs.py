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
    owner_user_id, diver_id = raw.get("owner_user_id"), raw.get("diver_id")
    if (
        type(owner_user_id) is not int or owner_user_id < 1
        or type(diver_id) is not int or diver_id < 1
    ):
        raise ValueError("Personal clip profile missing owner_user_id or diver_id")
    arrays = tuple(np.asarray(raw[k], dtype=float) for k in ("fill", "center", "scale", "weights"))
    if any(v.shape != (PALETTE_SIZE * 2,) or not np.isfinite(v).all() for v in arrays):
        raise ValueError("Invalid personal clip profile")
    fill, center, scale, weights = arrays
    threshold, intercept = float(raw["threshold"]), float(raw["intercept"])
    if (scale <= 0).any() or not (0 < threshold <= 1) or not np.isfinite(intercept):
        raise ValueError("Invalid personal clip calibration")
    detect = PersonDetector(path.parent / "person.onnx")
    return owner_user_id, diver_id, fill, center, scale, weights, intercept, threshold, detect


def _profile_key(owner_user_id: int, diver_id: int) -> str:
    return f"{owner_user_id}:{diver_id}"


def _active_profile():
    path = _profile_path()
    if not path.is_file():
        return None
    return _load_profile(path, path.stat().st_mtime_ns)


def _target_matches(target: dict | None, owner_user_id: int, diver_id: int) -> bool:
    if target is None:
        return True
    return target.get("owner_user_id") == owner_user_id and target.get("diver_id") == diver_id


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
           features TEXT NOT NULL, score REAL, sent INTEGER NOT NULL DEFAULT 0,
           profile_key TEXT, deferred INTEGER NOT NULL DEFAULT 0
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(observation)")}
    if "profile_key" not in columns:
        db.execute("ALTER TABLE observation ADD COLUMN profile_key TEXT")
    if "deferred" not in columns:
        db.execute("ALTER TABLE observation ADD COLUMN deferred INTEGER NOT NULL DEFAULT 0")
    db.execute("CREATE INDEX IF NOT EXISTS observation_video ON observation(video, id)")
    return db


def _describe(frames, detect):
    from .personal_clip_features import describe

    return describe(frames, detect)


def _unsent_count_in(db: sqlite3.Connection, profile_key: str) -> int:
    return int(db.execute(
        "SELECT COUNT(*) FROM observation WHERE sent=0 AND score IS NOT NULL AND profile_key=?",
        (profile_key,),
    ).fetchone()[0])


def _unsent_count(profile_key: str | None = None) -> int:
    path = _root() / "observations.sqlite3"
    if not path.is_file():
        return 0
    if profile_key is None:
        profile = _active_profile()
        if profile is None:
            return 0
        profile_key = _profile_key(profile[0], profile[1])
    with closing(_connect(path)) as db:
        return _unsent_count_in(db, profile_key)


async def personal_queue_full(target: dict | None = None) -> bool:
    if not _profile_path().is_file():
        return False

    def _check() -> bool:
        profile = _active_profile()
        if profile is None or not _target_matches(target, profile[0], profile[1]):
            return False
        return _unsent_count(_profile_key(profile[0], profile[1])) >= MAX_UNSENT

    try:
        return await asyncio.to_thread(_check)
    except Exception:
        return False


def _score_video(db: sqlite3.Connection, video_id: int, profile) -> None:
    import numpy as np

    owner_user_id, diver_id, fill, center, scale, weights, intercept, threshold, _ = profile
    profile_key = _profile_key(owner_user_id, diver_id)
    rows = db.execute("""
        SELECT id, features, sent, score FROM observation WHERE video=?
        ORDER BY id DESC LIMIT ?
    """, (video_id, RECORDING_WINDOW)).fetchall()
    if len(rows) < MIN_RECORDING_OBSERVATIONS:
        return
    vectors = np.array([json.loads(row[1]) for row in rows], dtype=float)
    median = np.ma.median(np.ma.masked_invalid(vectors), axis=0).filled(np.nan)
    relative = np.concatenate((vectors, vectors - median), axis=1)
    relative = np.where(np.isfinite(relative), relative, fill)
    logits = ((relative - center) / scale) @ weights + intercept
    scores = 1 / (1 + np.exp(-np.clip(logits, -50, 50)))
    eligible = sorted(
        (
            (float(score), row[0])
            for row, score in zip(rows, scores)
            if score >= threshold and row[2] == 0 and row[3] is None
        ),
        key=lambda pair: (-pair[0], pair[1]),
    )
    db.execute(
        "UPDATE observation SET deferred=0 WHERE video=? AND deferred=1 AND profile_key=?",
        (video_id, profile_key),
    )
    if not eligible:
        return
    slots = max(0, MAX_UNSENT - _unsent_count_in(db, profile_key))
    promote = eligible[:slots]
    overflow = eligible[slots:]
    if promote:
        db.executemany(
            "UPDATE observation SET score=?, profile_key=?, deferred=0 WHERE id=? AND sent=0 AND score IS NULL",
            [(score, profile_key, row_id) for score, row_id in promote],
        )
    if overflow:
        db.executemany(
            "UPDATE observation SET deferred=1, profile_key=? WHERE id=? AND sent=0 AND score IS NULL",
            [(profile_key, row_id) for _, row_id in overflow],
        )


def _observe(ffmpeg: str, preview: Path, candidate: dict, target: dict | None = None) -> None:
    import numpy as np

    profile = _active_profile()
    if profile is None:
        return
    owner_user_id, diver_id = profile[0], profile[1]
    if not _target_matches(target, owner_user_id, diver_id):
        return
    profile_key = _profile_key(owner_user_id, diver_id)
    if _unsent_count(profile_key) >= MAX_UNSENT:
        raise PersonalQueueFull("Personal suggestion queue reached capacity")
    detect = profile[8]
    frames = _preview_frames(ffmpeg, preview, candidate["detection_s"] - candidate["start_s"] - 3)
    vector = _describe(frames, detect)
    if vector is None:
        return
    values = [float(value) if np.isfinite(value) else None for value in vector]
    candidate_json = json.dumps(candidate, separators=(",", ":"), allow_nan=False)
    with closing(_connect(_root() / "observations.sqlite3")) as db, db:
        if _unsent_count_in(db, profile_key) >= MAX_UNSENT:
            raise PersonalQueueFull("Personal suggestion queue reached capacity")
        db.execute(
            "UPDATE observation SET score=NULL, deferred=0, profile_key=NULL "
            "WHERE sent=0 AND (profile_key IS NULL OR profile_key!=?) AND (score IS NOT NULL OR deferred=1)",
            (profile_key,),
        )
        db.execute("""
            INSERT INTO observation (id, video, candidate, features) VALUES (?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET candidate=excluded.candidate, features=excluded.features,
                score=NULL, sent=0, profile_key=NULL, deferred=0
            WHERE observation.candidate!=excluded.candidate
        """, (candidate["id"], candidate["video_id"], candidate_json, json.dumps(values)))
        db.execute("""
            DELETE FROM observation WHERE id IN (
                SELECT id FROM observation WHERE sent=1 OR score IS NULL
                ORDER BY deferred DESC, id DESC LIMIT -1 OFFSET ?
            )
        """, (MAX_OBSERVATIONS,))
        _score_video(db, candidate["video_id"], profile)


def _unsent() -> list[dict]:
    profile = _active_profile()
    path = _root() / "observations.sqlite3"
    if profile is None or not path.is_file():
        return []
    profile_key = _profile_key(profile[0], profile[1])
    with closing(_connect(path)) as db:
        return [
            json.loads(row[0]) for row in db.execute("""
                SELECT candidate FROM observation WHERE sent=0 AND score IS NOT NULL AND profile_key=?
                ORDER BY score DESC, id LIMIT ?
            """, (profile_key, BATCH_SIZE))
        ]


def _mark_sent(items: list[dict], profile_key: str) -> None:
    with closing(_connect(_root() / "observations.sqlite3")) as db, db:
        db.executemany(
            "UPDATE observation SET sent=1, deferred=0 WHERE id=? AND candidate=? AND profile_key=?",
            [(item["id"], json.dumps(item, separators=(",", ":"), allow_nan=False), profile_key) for item in items],
        )
        videos = [
            row[0]
            for row in db.execute(
                "SELECT DISTINCT video FROM observation WHERE deferred=1 AND sent=0 AND score IS NULL AND profile_key=? ORDER BY video",
                (profile_key,),
            ).fetchall()
        ]
        if not videos:
            return
        profile = _active_profile()
        if profile is None or _profile_key(profile[0], profile[1]) != profile_key:
            return
        for video_id in videos:
            if _unsent_count_in(db, profile_key) >= MAX_UNSENT:
                break
            _score_video(db, video_id, profile)


async def flush_personal_suggestions(sync_client, agent_id: str) -> None:
    global _next_retry
    if not _profile_path().is_file() or time.monotonic() < _next_retry:
        return
    try:
        def _next_batch():
            profile = _active_profile()
            if profile is None:
                return None
            owner_user_id, diver_id = profile[0], profile[1]
            profile_key = _profile_key(owner_user_id, diver_id)
            path = _root() / "observations.sqlite3"
            if not path.is_file():
                return None
            with closing(_connect(path)) as db:
                items = [
                    json.loads(row[0]) for row in db.execute("""
                        SELECT candidate FROM observation WHERE sent=0 AND score IS NOT NULL AND profile_key=?
                        ORDER BY score DESC, id LIMIT ?
                    """, (profile_key, BATCH_SIZE))
                ]
            return (owner_user_id, diver_id, profile_key, items) if items else None

        batch = await asyncio.to_thread(_next_batch)
        if batch:
            owner_user_id, diver_id, profile_key, items = batch
            await sync_client.publish_personal_clip_suggestions(agent_id, owner_user_id, diver_id, items)
            await asyncio.to_thread(_mark_sent, items, profile_key)
    except Exception as exc:
        _next_retry = time.monotonic() + RETRY_SECONDS
        logger.warning("Personal preview result delivery will retry (%s)", type(exc).__name__)


async def observe_personal_preview(ffmpeg: str, preview: Path, job: dict) -> None:
    if "personal" not in job or not _profile_path().is_file():
        return
    try:
        await asyncio.to_thread(_observe, ffmpeg, preview, job["personal"], job.get("personal_target"))
    except PersonalQueueFull:
        raise
    except Exception as exc:
        logger.warning("Personal preview analysis skipped (%s)", type(exc).__name__)
