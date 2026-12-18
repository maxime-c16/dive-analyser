"""Appearance vector of the diver of one triage candidate (Mac worker side).

Port of the strict ("v3") take-off crop extractor of
``experiments/diver_id/takeoff_crops.py`` without torch or ultralytics:

1. Read a window of the source recording that ends ``post`` seconds after the
   detector time (normally 2.5 s; less at the end of a recording).
2. Find the fall from motion alone (moving blobs on a small grey copy, then a
   gravity parabola fitted by RANSAC that ends near the detector time plus the
   recording's usual offset, learned from its earlier clips; -0.1 s before
   four were seen). Gravity gives the scale, so the expected body height.
3. Look for the diver in a magnified square around the top of the fall with a
   YOLO11s person detector (ONNX): the upright person of the expected size
   who stood where the flight starts and is gone after the entry. Follow that
   person back in time, stopping rather than switching person, and keep up to
   eight native-resolution crops.
4. Embed each crop with CLIP-ReID ViT-B/16 (ONNX, flip averaged) and pool:
   L2-normalised mean of the L2-normalised crop vectors.

``doubt`` is the extractor's ``loose_scale`` flag (the fall scale did not fit
any person and a looser size gate found one). ``subject_conf`` and
``ambiguous`` are returned for later use.

Run as ``python -m src.diver_identity WINDOW --models DIR`` it prints one JSON
line (the vector as base64 of little-endian float32).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

MODEL_NAME = "clip-reid-b16-v1"
VECTOR_DIM = 1280
MIN_CROPS = 3
# Fall end minus detector time. It depends on the recording (-0.3 to +0.2 s
# measured); the worker learns it per recording from the clips it already saw
# (``recording_offset``) and uses this value until it has seen four.
FALL_OFFSET_S = -0.1
SURVEY_MIN = 4
SURVEY_KEEP = 40
PRE_S = 8.0  # window before the detector time
POST_S = 2.5  # window after the detector time

FPS = 15  # full-resolution frames for people
MFPS = 30  # small grey frames for motion
MW, MH = 360, 640
WIDTH, HEIGHT = 1080, 1920
K = WIDTH / MW  # small to full resolution
SPAN = 9.5  # seconds analysed, ending at the end of the window
G = 9.81
# Expected standing box height in metres of fall scale (see the experiment).
BODY = 2.45

CLIP_SIZE = (128, 256)  # width, height
DETECT_SIZE = 640
DETECT_CONF = .15
DETECT_IOU = .6


# --------------------------------------------------------------------------
# Video


def duration(path: Path, ffprobe: str = "ffprobe") -> float:
    out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True, timeout=60)
    return float(out.stdout)


def display_size(path: Path, ffprobe: str = "ffprobe") -> tuple[int, int]:
    """Width and height after the rotation metadata is applied."""
    out = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height:stream_side_data=rotation", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True, timeout=60)
    stream = (json.loads(out.stdout).get("streams") or [{}])[0]
    w, h = int(stream.get("width") or 0), int(stream.get("height") or 0)
    rotation = next((int(d["rotation"]) for d in stream.get("side_data_list") or [] if "rotation" in d), 0)
    return (h, w) if abs(rotation) % 180 == 90 else (w, h)


class Decoder:
    def __init__(self, ffmpeg: str = "ffmpeg", hwaccel: bool = True):
        self.ffmpeg = ffmpeg
        self.hwaccel = hwaccel

    def frames(self, path: Path, start: float, length: float, vf: str, size: int, fmt: str):
        cmd = [self.ffmpeg, "-nostdin", "-v", "error", "-threads", "2",
               *(["-hwaccel", "videotoolbox"] if self.hwaccel else []),
               "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(path),
               "-vf", vf, "-pix_fmt", fmt, "-f", "rawvideo", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        read = 0
        try:
            while len(raw := proc.stdout.read(size)) == size:
                read += 1
                yield raw
            # A window that cannot be decoded to its end is a failure, not a clip without a diver.
            if proc.wait() != 0:
                raise RuntimeError("Window could not be decoded")
        finally:
            proc.kill()
            proc.wait()

    def grey(self, path: Path, start: float, length: float) -> np.ndarray:
        """Small display-oriented grey frames at MFPS."""
        raw = list(self.frames(path, start, length, f"fps={MFPS},scale={MW}:{MH}", MW * MH, "gray"))
        return np.frombuffer(b"".join(raw), np.uint8).reshape(-1, MH, MW)

    def squares(self, path: Path, start: float, length: float, roi):
        """Full-resolution frames of the square ``roi`` (x0, y0, side) at FPS."""
        x0, y0, side = roi
        vf = f"fps={FPS},crop={side}:{side}:{x0}:{y0}"
        for raw in self.frames(path, start, length, vf, side * side * 3, "bgr24"):
            yield np.frombuffer(raw, np.uint8).reshape(side, side, 3)


# --------------------------------------------------------------------------
# Fall from motion


def motion_blobs(frames: np.ndarray, step: int = 2, min_area: int = 20, per_frame: int = 25) -> np.ndarray:
    """Moving blobs per frame: rows of (frame, x, y, height, width, area).

    A pixel moves at ``t`` when it differs from both ``t-step`` and ``t+step``
    by more than its own usual flicker (water glitter flickers all the time).
    """
    if len(frames) <= 2 * step:
        return np.empty((0, 6))
    g = np.stack([cv2.GaussianBlur(f, (5, 5), 0) for f in frames]).astype(np.int16)
    d = np.abs(g[step:] - g[:-step])
    noise = np.percentile(d[::3], 75, axis=0)
    thr = np.maximum(14, 3 * noise + 6)
    kernel = np.ones((3, 3), np.uint8)
    out = []
    for t in range(step, len(g) - step):
        mask = (np.minimum(d[t - step], d[t]) > thr).astype(np.uint8)
        mask = cv2.dilate(cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel), kernel, iterations=2)
        n, _, stats, centres = cv2.connectedComponentsWithStats(mask, connectivity=8)
        found = [(t, *centres[i], stats[i][3], stats[i][2], stats[i][4]) for i in range(1, n) if stats[i][4] >= min_area]
        found.sort(key=lambda r: -r[5])
        out += found[:per_frame]
    return np.array(out, float).reshape(-1, 6)


def _fall_score(a, b, c, x0, vx, tk, blobs, keep, target, fps):
    t, x, y = blobs[:, 0] / fps, blobs[:, 1], blobs[:, 2]
    apex = tk - b / (2 * c)
    if abs(vx) > 60 + .4 * b:
        return None
    dt = t - tk
    tol = 4 + .6 * np.sqrt(blobs[:, 5])
    ok = keep & (np.abs(x - (x0 + vx * dt)) < tol) & (np.abs(y - (a + b * dt + c * dt * dt)) < tol) & (t >= apex - .55)
    frames = np.unique(blobs[ok, 0].astype(int))
    if len(frames) < 6:
        return None
    run = max(np.split(frames, np.flatnonzero(np.diff(frames) > 4) + 1), key=len)
    end = run[-1] / fps
    # From the top of the flight to the water: about 1 m to 10 m of fall.
    if not (.4 <= end - apex <= 1.7) or len(run) < 6:
        return None
    ok &= (blobs[:, 0] >= run[0]) & (blobs[:, 0] <= run[-1])
    # Gravity gives metres per pixel; the moving blobs must be body sized and
    # the body must hit the water fast (a walk fits a flat parabola too).
    body = float(np.median(blobs[ok, 3])) * G / (2 * c)
    entry_speed = (b + 2 * c * (end - tk)) * G / (2 * c)
    drop = c * (end - max(apex, run[0] / fps)) ** 2
    if entry_speed < 3.0 or not (.25 <= body <= 3.5) or drop < .8 * np.median(blobs[ok, 3]):
        return None
    off_scale = max(0.0, np.log(body / 2.4)) + max(0.0, np.log(.35 / body))
    gaps = run[-1] - run[0] + 1 - len(run)
    score = len(run) - .25 * gaps - 10 * abs(end - target / fps) - 8 * off_scale
    return {"score": float(score), "a": float(a), "b": float(b), "c": float(c), "x0": float(x0), "vx": float(vx),
            "tk": float(tk), "apex": float(apex), "start": int(run[0]), "end": int(run[-1]), "n": len(run),
            "inliers": ok, "body": body}


def fit_fall(blobs: np.ndarray, target: float, fps: float = MFPS, tries: int = 3000, seed: int = 0,
             exclude: np.ndarray | None = None) -> dict | None:
    """Gravity parabola through moving blobs that ends near frame ``target`` (RANSAC)."""
    if len(blobs) < 6:
        return None
    rng = np.random.default_rng(seed)
    keep = np.ones(len(blobs), bool) if exclude is None else ~exclude
    t, x, y = blobs[:, 0] / fps, blobs[:, 1], blobs[:, 2]
    when = target / fps
    ends = np.flatnonzero(keep & (t >= when - .7) & (t <= when + .4))
    if not len(ends):
        return None
    best = None
    for _ in range(tries):
        k = ends[rng.integers(len(ends))]
        early = np.flatnonzero(keep & (t <= t[k] - .25) & (t >= t[k] - 2.2))
        if not len(early):
            continue
        i = early[rng.integers(len(early))]
        mid = np.flatnonzero(keep & (t > t[i] + .04) & (t < t[k] - .04))
        if not len(mid):
            continue
        j = mid[rng.integers(len(mid))]
        dt = np.array([t[i], t[j], t[k]]) - t[k]
        a, b, c = np.linalg.solve(np.c_[np.ones(3), dt, dt * dt], [y[i], y[j], y[k]])
        if not (25 <= c <= 1200) or b <= 0:
            continue
        fit = _fall_score(a, b, c, x[k], (x[k] - x[i]) / (t[k] - t[i]), t[k], blobs, keep, target, fps)
        if fit and (best is None or fit["score"] > best["score"]):
            best = fit
    for _ in range(2 if best else 0):
        ok = best["inliers"]
        dt = t[ok] - best["tk"]
        a, b, c = np.linalg.lstsq(np.c_[np.ones(ok.sum()), dt, dt * dt], y[ok], rcond=None)[0]
        vx, x0 = np.polyfit(dt, x[ok], 1)
        if not (25 <= c <= 1200) or b <= 0:
            break
        fit = _fall_score(a, b, c, x0, vx, best["tk"], blobs, keep, target, fps)
        if fit is None or fit["n"] < .8 * best["n"]:
            break
        best = fit
    return best


def fall_point(fall: dict, t: float) -> tuple[float, float]:
    """Position on the fitted parabola at ``t`` seconds (motion clock)."""
    dt = t - fall["tk"]
    return fall["x0"] + fall["vx"] * dt, fall["a"] + fall["b"] * dt + fall["c"] * dt * dt


def falls(blobs: np.ndarray, target: float, fps: float = MFPS) -> tuple[dict | None, dict | None]:
    """Best fall and, if any, a competing one elsewhere in the picture."""
    best = fit_fall(blobs, target, fps)
    if best is None:
        return None, None
    other = fit_fall(blobs, target, fps, seed=1, exclude=best["inliers"])
    if other is not None:
        top = fall_point(best, max(best["apex"], best["start"] / fps))
        far = np.hypot(*np.subtract(top, fall_point(other, max(other["apex"], other["start"] / fps))))
        if far < BODY * 2 * best["c"] / G or other["score"] < .6 * best["score"]:
            other = None
    return best, other


# --------------------------------------------------------------------------
# The person who made the fall


def iou(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / ((a[2]-a[0]) * (a[3]-a[1]) + (b[2]-b[0]) * (b[3]-b[1]) - w * h)


def look(image, box):
    """Hue, saturation and brightness histogram of the body core."""
    x1, y1, x2, y2 = (int(v) for v in box[:4])
    w, h = x2 - x1, y2 - y1
    patch = image[max(0, int(y1 + .12 * h)):max(0, int(y2 - .1 * h)), max(0, int(x1 + .25 * w)):max(0, int(x2 - .25 * w))]
    if patch.size < 60:
        return None
    if patch.shape[0] > 64:
        patch = cv2.resize(patch, (max(2, patch.shape[1] * 64 // patch.shape[0]), 64), interpolation=cv2.INTER_AREA)
    hist = cv2.calcHist([cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)], [0, 1, 2], None, [9, 4, 4], [0, 180, 0, 256, 0, 256]).ravel()
    return hist / max(float(hist.sum()), 1.0)


def similar(a, b) -> float:
    return 1.0 if a is None or b is None else float(np.minimum(a, b).sum())


def stayed(box, later) -> bool:
    """Someone is still at this place once the diver is in the water."""
    return any(iou(box, o) > .35 for boxes in later for o in boxes)


def find_anchors(dets, times: dict, path_at, height: float, later, apex: float, keep: int = 3, sizes=(.45, 1.7)):
    """People who may be the diver just before the flight, best first: (frame, index, score).

    The diver stands upright where the rising part of the fitted path starts,
    about 0.2 to 0.9 s before the top (``apex``), at the height expected from
    gravity. A person still standing at the same place after the entry is not
    the diver. ``sizes`` bounds the box height relative to ``height``.
    """
    rise = [path_at(apex - u) for u in np.arange(0, .56, .05)]
    found = []
    for f in dets:
        t = times[f]
        if not (apex - .9 <= t <= apex - .1):
            continue
        for n, b in enumerate(dets[f]):
            w, h = b[2] - b[0], b[3] - b[1]
            if not (sizes[0] * height <= h <= sizes[1] * height) or h < 1.15 * w:
                continue
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            dist = min(np.hypot(cx - px, cy - py) for px, py in rise) / max(h, .5 * height)
            if dist > .8 or stayed(b, later):
                continue
            score = 1 - dist + .3 * b[4] - .5 * min(1.0, abs(np.log(h / height))) - .5 * abs(t - (apex - .45))
            found.append((f, n, float(score)))
    found.sort(key=lambda a: -a[2])
    picked = []
    for f, n, score in found:
        b = dets[f][n]
        # One candidate per person: skip boxes that overlap a better one at a close time.
        if any(abs(times[f] - times[g]) < .35 and iou(b, dets[g][m]) > .3 for g, m, _ in picked):
            continue
        picked.append((f, n, score))
        if len(picked) == keep:
            break
    return picked


def follow_back(dets, images, order, start, others, times, height: float | None = None):
    """Follow one person back in time from ``start`` = (frame, index), newest first.

    Stops instead of switching: when nobody fits, when two people fit about as
    well, or when the best fit is someone who is still there after takeoff.
    """
    f0, n0 = start
    box = dets[f0][n0]
    seen = look(images[f0], box)
    track, missed, last_t = [start], 0, times[f0]
    for f in order:
        if times[f] >= times[f0]:
            continue
        cx, cy, h, w = (box[0]+box[2]) / 2, (box[1]+box[3]) / 2, box[3]-box[1], box[2]-box[0]
        gap = last_t - times[f]
        reach = (.25 + 2.2 * gap) * max(h, w)
        scored = []
        for m, cand in enumerate(dets[f]):
            dist = float(np.hypot((cand[0]+cand[2]) / 2 - cx, (cand[1]+cand[3]) / 2 - cy))
            ratio = (cand[3]-cand[1]) / max(h, 1)
            overlap = iou(box, cand)
            if (dist > reach and overlap < .3) or not (.6 < ratio < 1.6):
                continue
            if height is not None and not (.4 * height <= cand[3] - cand[1] <= 1.8 * height):
                continue
            same = similar(seen, look(images[f], cand))
            if same < .35:
                continue
            scored.append((overlap + .6 * max(0.0, 1 - dist / reach) + .8 * same + .1 * cand[4], m, cand))
        scored.sort(key=lambda s: -s[0])
        if len(scored) > 1 and scored[1][0] > .85 * scored[0][0] and iou(scored[0][2], scored[1][2]) < .5:
            break  # two people fit: stop rather than guess
        if not scored or any(iou(scored[0][2], o) > .5 for o in others):
            missed += 1
            if missed > 3:
                break
            continue
        missed, box, last_t = 0, scored[0][2], times[f]
        now = look(images[f], box)
        if now is not None:
            seen = now if seen is None else .85 * seen + .15 * now
        track.append((f, scored[0][1]))
    return track


def same_person(one, two, dets) -> bool:
    """Two tracks share a box (same frame, overlapping) somewhere."""
    boxes = {}
    for f, n in one:
        boxes.setdefault(f, []).append(dets[f][n])
    return any(iou(dets[f][n], b) > .5 for f, n in two for b in boxes.get(f, []))


def choose(track, dets, times, side: int, count: int, takeoff: float):
    """Upright, whole, unobstructed boxes spread across the approach."""
    good = []
    for f, n in track:
        b = dets[f][n]
        w, h = b[2]-b[0], b[3]-b[1]
        edge = b[0] < 2 or b[1] < 2 or b[2] > side-2 or b[3] > side-2
        crowded = any(iou(b, o) > .12 for m, o in enumerate(dets[f]) if m != n)
        if h >= 1.5 * w and h >= 36 and b[4] >= .3 and not edge and not crowded:
            good.append((f, n))
    good = [p for p in good if times[p[0]] <= takeoff + .1]
    calm = [p for p in good if times[p[0]] <= takeoff - .4]
    if len(calm) >= 3:
        good = calm
    good.sort(key=lambda p: times[p[0]])
    if len(good) <= count:
        return good
    return [good[i] for i in np.linspace(0, len(good)-1, count).round().astype(int)]


def confidence(fall, ambiguous: bool, anchor_score, picks, track, standing: float) -> float:
    """How sure the crops show the diver of this clip, in 0..1 (heuristic)."""
    if fall is None or not picks:
        return 0.0
    conf = min(1.0, fall["n"] / 25) * .25 + np.clip(anchor_score, 0, 1.3) / 1.3 * .3
    conf += min(1.0, len(track) / 20) * .2 + min(1.0, len(picks) / 5) * .15
    conf += .1 * float(np.clip(1 - abs(np.log(max(standing, 1e-3))), 0, 1))
    if ambiguous:
        conf *= .6
    return round(float(np.clip(conf, 0, 1)), 3)


def survey_end(path: Path, decoder: Decoder | None = None, *, post: float = POST_S,
               ffprobe: str = "ffprobe") -> float | None:
    """Fall end minus detector time, fitted without any prior offset (the experiment's survey pass)."""
    decoder = decoder or Decoder()
    total = duration(path, ffprobe)
    hit = total - post
    m0 = max(0.0, hit - 3.0)
    small = decoder.grey(path, m0, 3.6)
    if len(small) < MFPS:
        return None
    fall = fit_fall(motion_blobs(small), (hit - m0) * MFPS, tries=2000)
    return None if fall is None else round(m0 + fall["end"] / MFPS - hit, 3)


def recording_offset(ends) -> float:
    """The densest half second of earlier fall ends of the recording (its median), or the default."""
    ends = np.asarray([e for e in ends if e is not None][-SURVEY_KEEP:], float)
    if len(ends) < SURVEY_MIN:
        return FALL_OFFSET_S
    # The densest half second, not the median: other dives spread the tails.
    best = max(ends, key=lambda e: int((np.abs(ends - e) <= .25).sum()))
    return round(float(np.median(ends[np.abs(ends - best) <= .25])), 3)


def extract(path: Path, detector, decoder: Decoder | None = None, *, post: float = POST_S,
            offset: float = FALL_OFFSET_S, count: int = 8, ffprobe: str = "ffprobe") -> dict:
    """Crops of the diver in a window whose detector time is ``post`` seconds before its end.

    Returns ``n``, ``crops`` (BGR arrays), ``loose_scale``, ``ambiguous``,
    ``subject_conf`` and ``why`` when fewer than three crops were found.
    """
    decoder = decoder or Decoder()
    if display_size(path, ffprobe) != (WIDTH, HEIGHT):
        return _empty("unsupported_size")
    total = duration(path, ffprobe)
    start = max(0.0, total - SPAN)
    hit = total - post
    end = hit + offset
    m0 = max(0.0, end - 3.0)
    small = decoder.grey(path, m0, 3.6)
    if len(small) < MFPS:
        return _empty("unreadable")
    blobs = motion_blobs(small)
    fall, other = falls(blobs, (end - m0) * MFPS)
    if fall is None:
        return _empty("no_descent")
    fall_end = m0 + fall["end"] / MFPS
    top_t = max(fall["apex"], fall["start"] / MFPS)
    takeoff_t = max(fall["apex"] - .45, fall["start"] / MFPS - .2)

    def path_full(t):  # t in seconds from the start of the file
        x, y = fall_point(fall, t - m0)
        return x * K, y * K

    tx, ty = path_full(m0 + top_t)
    height = BODY * 2 * fall["c"] / G * K  # standing height in full-resolution pixels
    # Even sizes: ffmpeg crops 4:2:0 video on even pixels only.
    side = int(np.clip(4.5 * height, 480, WIDTH)) // 2 * 2
    x0 = int(np.clip(tx - side / 2, 0, WIDTH - side)) // 2 * 2
    y0 = int(np.clip(ty + .2 * height - side * .55, 0, HEIGHT - side)) // 2 * 2
    first = max(start, m0 + takeoff_t - 4.3)
    last = min(total - .05, fall_end + 1.3)
    t_top = m0 + top_t
    t_off = m0 + takeoff_t

    def when(f: int) -> float:
        return first + f / FPS

    # Only the frames the detector looks at are kept (the experiment decoded
    # them all, then used the same selection).
    images, near, approach, later = {}, [], [], []
    for f, image in enumerate(decoder.squares(path, first, last - first, (x0, y0, side))):
        t = when(f)
        if t_off - 1.0 <= t <= t_top + .1:
            near.append(f)
        elif t < t_off - 1.0 and round((t_off - 1.0 - t) * FPS) % 2 == 0:
            approach.append(f)
        elif t >= fall_end + .4 and len(later) < 3 and (not later or f - later[-1] == 3):
            later.append(f)  # every third frame from 0.4 s after the entry, three at most
        else:
            continue
        images[f] = image
    if not images:
        return _empty("unreadable")
    times = {f: when(f) for f in images}
    wanted = sorted(set(near + approach + later))
    found = detector([images[f] for f in wanted])
    dets = dict(zip(wanted, found, strict=True))
    after = [dets[f] for f in later]
    local = {f: dets[f] for f in near + approach}

    def path_roi(t):
        x, y = path_full(t)
        return x - x0, y - y0

    item = {"ambiguous": other is not None, "loose_scale": False}
    anchors = find_anchors({f: local[f] for f in near}, times, path_roi, height, after, t_top)
    gate = height
    if not anchors:
        # The fall underestimates the scale of some divers close to the camera.
        anchors = find_anchors({f: local[f] for f in near}, times, path_roi, height, after, t_top, sizes=(1.7, 5.0))
        gate, item["loose_scale"] = None, True
    if not anchors:
        return {**_empty("no_anchor"), **item}
    order = sorted(local, key=lambda f: -times[f])
    others = [b for boxes in after for b in boxes]
    tries = []
    for anchor in anchors:
        track = follow_back(local, images, order, anchor[:2], others, times, gate)
        picks = choose(track, local, times, side, count, t_off)
        tries.append((anchor[2] + .3 * min(len(picks), 5) / 5, anchor, track, picks))
    tries.sort(key=lambda r: -r[0])
    _, anchor, track, picks = tries[0]
    # Two different people explain the fall about as well: say so. A runner-up
    # whose track meets the chosen one is the same person at another moment.
    for score2, _, track2, picks2 in tries[1:]:
        if len(picks2) >= 3 and score2 > tries[0][0] - .15 and not same_person(track, track2, local):
            item["ambiguous"] = True
    crops = []
    for f, n in picks:
        b = local[f][n]
        w, h = b[2]-b[0], b[3]-b[1]
        x1, y1 = max(0, int(b[0] - .15 * w)), max(0, int(b[1] - .08 * h))
        x2, y2 = min(side, int(b[2] + .15 * w)), min(side, int(b[3] + .08 * h))
        crops.append(np.ascontiguousarray(images[f][y1:y2, x1:x2]))
    stand = [local[f][n] for f, n in picks]
    standing = float(np.median([b[3]-b[1] for b in stand])) / height if stand else 0.0
    conf = confidence(fall, item["ambiguous"], anchor[2], picks, track, standing) * (.8 if gate is None else 1)
    return {"n": len(picks), "crops": crops, **item, "subject_conf": round(conf, 3),
            **({"why": "few_upright"} if len(picks) < MIN_CROPS else {})}


def _empty(why: str) -> dict:
    return {"n": 0, "crops": [], "ambiguous": False, "loose_scale": False, "subject_conf": None, "why": why}


# --------------------------------------------------------------------------
# Models (onnxruntime; Core ML when available, else CPU)


class _Runner:
    """One onnxruntime session; Core ML first when available, CPU if Core ML cannot run the model."""

    def __init__(self, path: Path, threads: int = 2, coreml: bool = True, model_format: str = "MLProgram"):
        import onnxruntime as ort

        self.path, self.threads = path, threads
        options = self._options(threads)
        self.session = None
        if coreml and "CoreMLExecutionProvider" in ort.get_available_providers():
            try:
                self.session = ort.InferenceSession(
                    str(path), sess_options=options,
                    providers=[("CoreMLExecutionProvider", {"ModelFormat": model_format}), "CPUExecutionProvider"])
            except Exception:
                self.session = None
        if self.session is None:
            self.session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    @staticmethod
    def _options(threads: int):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        return options

    @property
    def coreml(self) -> bool:
        return "CoreMLExecutionProvider" in self.session.get_providers()

    def run(self, blob: np.ndarray) -> np.ndarray:
        try:
            return self.session.run(None, {self.input_name: blob})[0]
        except Exception:
            if not self.coreml:
                raise
        import onnxruntime as ort

        self.session = ort.InferenceSession(str(self.path), sess_options=self._options(self.threads),
                                            providers=["CPUExecutionProvider"])
        return self.session.run(None, {self.input_name: blob})[0]


def nms(boxes: np.ndarray, scores: np.ndarray, threshold: float) -> list[int]:
    """Greedy non-maximum suppression (same rule as torchvision: drop IoU > threshold)."""
    order = np.argsort(-scores, kind="stable")
    keep = []
    area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while len(order):
        i = order[0]
        keep.append(int(i))
        rest = order[1:]
        w = np.clip(np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0]), 0, None)
        h = np.clip(np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1]), 0, None)
        inter = w * h
        overlap = inter / np.maximum(area[i] + area[rest] - inter, 1e-9)
        order = rest[overlap <= threshold]
    return keep


class PersonDetector:
    """YOLO11s COCO ONNX (raw 84 x 8400 head); boxes whose best class is a person.

    Matches ultralytics ``predict(imgsz=640, conf=.15, iou=.6, classes=[0])``:
    centred letterbox with grey 114, linear resize, class-wise NMS, at most 300.
    """

    def __init__(self, path: Path, *, threads: int = 2, coreml: bool = True, batch: int = 8):
        self.runner = _Runner(path, threads, coreml)
        fixed = self.runner.session.get_inputs()[0].shape[0]
        self.batch = fixed if isinstance(fixed, int) else batch  # the shipped export is static, batch 1

    def _letterbox(self, image: np.ndarray):
        h, w = image.shape[:2]
        r = min(DETECT_SIZE / h, DETECT_SIZE / w)
        nw, nh = round(w * r), round(h * r)
        if (nw, nh) != (w, h):
            image = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
        dw, dh = (DETECT_SIZE - nw) / 2, (DETECT_SIZE - nh) / 2
        top, left = round(dh - .1), round(dw - .1)
        canvas = np.full((DETECT_SIZE, DETECT_SIZE, 3), 114, np.uint8)
        canvas[top:top + nh, left:left + nw] = image
        return canvas, r, left, top

    def __call__(self, images: list[np.ndarray]) -> list[np.ndarray]:
        out = []
        for i in range(0, len(images), self.batch):
            chunk = images[i:i + self.batch]
            boxed = [self._letterbox(im) for im in chunk]
            blob = np.stack([c[:, :, ::-1] for c, *_ in boxed]).transpose(0, 3, 1, 2).astype(np.float32) / 255.0
            raw = self.runner.run(np.ascontiguousarray(blob))
            for pred, (_, r, left, top), im in zip(raw, boxed, chunk, strict=True):
                out.append(self._boxes(pred.T, r, left, top, im.shape))
        return out

    @staticmethod
    def _boxes(pred: np.ndarray, r: float, left: int, top: int, shape) -> np.ndarray:
        cls = pred[:, 4:]
        best = cls.argmax(1)
        conf = cls[np.arange(len(cls)), best]
        keep = (best == 0) & (conf > DETECT_CONF)
        if not keep.any():
            return np.empty((0, 5), np.float32)
        xywh, conf = pred[keep, :4], conf[keep]
        boxes = np.c_[xywh[:, :2] - xywh[:, 2:] / 2, xywh[:, :2] + xywh[:, 2:] / 2]
        idx = nms(boxes, conf, DETECT_IOU)[:300]
        boxes = (boxes[idx] - [left, top, left, top]) / r
        boxes[:, (0, 2)] = boxes[:, (0, 2)].clip(0, shape[1])
        boxes[:, (1, 3)] = boxes[:, (1, 3)].clip(0, shape[0])
        return np.c_[boxes, conf[idx]].astype(np.float32)


class ClipReID:
    """CLIP-ReID ViT-B/16 ONNX: one L2-normalised 1280-d vector per BGR crop, flip averaged.

    CPU only: Core ML aborts the whole process on this graph (dynamic batch).
    """

    def __init__(self, path: Path, *, threads: int = 2, coreml: bool = False, batch: int = 8):
        self.runner = _Runner(path, threads, coreml)
        self.batch = batch

    @staticmethod
    def _prepare(bgr: np.ndarray) -> np.ndarray:
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        width, height = CLIP_SIZE
        interp = cv2.INTER_LANCZOS4 if (w < width or h < height) else cv2.INTER_AREA
        rgb = cv2.resize(rgb, (width, height), interpolation=interp).astype(np.float32) / 255.0
        return ((rgb - .5) / .5).transpose(2, 0, 1)

    def embed(self, crops: list[np.ndarray]) -> np.ndarray:
        out = []
        for i in range(0, len(crops), self.batch):
            views = np.stack([self._prepare(c) for c in crops[i:i + self.batch]])
            both = np.concatenate([views, views[:, :, :, ::-1]])
            z = self.runner.run(np.ascontiguousarray(both))
            out.append(z[:len(views)] + z[len(views):])
        if not out:
            return np.empty((0, VECTOR_DIM), np.float32)
        x = np.concatenate(out).astype(np.float32)
        return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-8)


def pooled(vectors: np.ndarray) -> np.ndarray:
    """L2-normalised mean of L2-normalised crop vectors."""
    mean = vectors.mean(axis=0)
    return (mean / max(float(np.linalg.norm(mean)), 1e-9)).astype(np.float32)


class Models:
    def __init__(self, directory: Path, *, threads: int = 2, coreml: bool = True):
        self.detector = PersonDetector(directory / "person.onnx", threads=threads, coreml=coreml)
        self.embedder = ClipReID(directory / "clip_reid.onnx", threads=threads)


def identify(path: Path, models: Models, decoder: Decoder | None = None, *, post: float = POST_S,
             earlier_ends=(), ffprobe: str = "ffprobe") -> dict:
    """``crops``, ``doubt``, ``vector`` (None below three crops), ``subject_conf``, ``ambiguous``.

    ``earlier_ends`` are the ``fall_end`` values of earlier clips of the same
    recording; this clip's own one is returned as ``fall_end``.
    """
    decoder = decoder or Decoder()
    fall_end = survey_end(path, decoder, post=post, ffprobe=ffprobe)
    offset = recording_offset(earlier_ends)
    found = extract(path, models.detector, decoder, post=post, offset=offset, ffprobe=ffprobe)
    vector = None
    if found["n"] >= MIN_CROPS:
        vector = pooled(models.embedder.embed(found["crops"]))
    return {"crops": int(found["n"]), "doubt": bool(found["loose_scale"]), "vector": vector,
            "subject_conf": found["subject_conf"], "ambiguous": bool(found["ambiguous"]),
            "fall_end": fall_end, "offset": offset, **({"why": found["why"]} if "why" in found else {})}


def encode_vector(vector: np.ndarray | None) -> str | None:
    if vector is None:
        return None
    return base64.b64encode(np.asarray(vector, dtype="<f4").tobytes()).decode("ascii")


def decode_vector(text: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(text), dtype="<f4")


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Diver appearance vector for one source window")
    parser.add_argument("window", type=Path)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--post", type=float, default=POST_S)
    parser.add_argument("--earlier-ends", default="", help="comma-separated fall_end values of earlier clips of the recording")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--cpu", action="store_true", help="never use Core ML")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = arguments().parse_args(argv)
    cv2.setNumThreads(args.threads)
    models = Models(args.models, threads=args.threads, coreml=not args.cpu)
    # A probe or decode failure exits non-zero: the worker reports nothing and the clip is tried again.
    earlier = [float(v) for v in args.earlier_ends.split(",") if v.strip()]
    result = identify(args.window, models, Decoder(args.ffmpeg), post=args.post, earlier_ends=earlier,
                      ffprobe=args.ffprobe)
    result["vector"] = encode_vector(result["vector"])
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    raise SystemExit(main())
