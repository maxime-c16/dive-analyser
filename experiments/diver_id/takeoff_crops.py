"""Cut full-resolution crops of the diver before takeoff.

Reads private source windows that end 2.5 s after the detector hit. The fall is
found from motion alone: moving blobs at 30 fps on a small grey copy, then a
gravity parabola fitted by RANSAC that ends in the water near the usual time of
the recording. Gravity also gives the scale, so the expected body height in
pixels. The person on the board is found in a magnified square around the top
of the fall, as the one who springs there before takeoff and is gone once the
diver is in the water, then followed back in time, up to about 7 s before
takeoff, without ever switching person. Every crop gets a quality (upright,
whole, not hidden by someone else); weaker views are kept when there are not
enough good ones.

When two falls happen at the same time, where dives usually happen in the
recording (``places.json``, from ``--survey``) picks one; if it cannot, the
other one's crops go to ``<id>/alt/`` and the clip is marked ambiguous.

Index line per clip (``index-<shard>.jsonl``): ``n``, ``boxes`` (time from the
hit, x1, y1, x2, y2, detector confidence), ``quality`` (parallel to
``boxes``), ``subject_conf``, ``ambiguous``, fall fields, ``why`` when fewer
than 3 crops, and ``alt`` (same fields) for an undecided competing fall.
Aggregate counts only on stdout.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
from pathlib import Path

import cv2
import numpy as np

FPS = 15  # full-resolution frames for people
MFPS = 30  # small grey frames for motion
MW, MH = 360, 640
WIDTH, HEIGHT = 1080, 1920
K = WIDTH / MW  # small to full resolution
SPAN = 11.5  # seconds analysed at most, ending at the end of the window (windows are about 10.7 s)
APPROACH = 6.8  # seconds of approach searched before the takeoff
POST = 2.5  # seconds kept after the detector hit
G = 9.81
# Expected standing box height in metres of fall scale. Measured on DEV clips:
# standing boxes are 1.44x the 1.7 m a fitted parabola implies (raised arms,
# blobs that trail the body), 10-90 % range 0.6-1.25x of this value.
BODY = 2.45
# Box heights accepted around that, relative: arms raised above the head make
# standing boxes up to about twice the expected height.
SIZES = (.45, 2.2)


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    return float(out.stdout)


def _decode(path: Path, start: float, length: float, vf: str, size: int, fmt: str):
    cmd = ["ffmpeg", "-v", "error", "-threads", "2", "-hwaccel", "videotoolbox", "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
           "-i", str(path), "-vf", vf, "-pix_fmt", fmt, "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    try:
        while len(raw := proc.stdout.read(size)) == size:
            yield raw
    finally:
        proc.kill()
        proc.wait()


def grey(path: Path, start: float, length: float) -> np.ndarray:
    """Small display-oriented grey frames at MFPS."""
    raw = list(_decode(path, start, length, f"fps={MFPS},scale={MW}:{MH}", MW * MH, "gray"))
    return np.frombuffer(b"".join(raw), np.uint8).reshape(-1, MH, MW)


def crops_at(path: Path, start: float, length: float, roi):
    """Full-resolution frames of the square ``roi`` (x0, y0, side) at FPS."""
    x0, y0, side = roi
    vf = f"fps={FPS},crop={side}:{side}:{x0}:{y0}"
    for raw in _decode(path, start, length, vf, side * side * 3, "bgr24"):
        yield np.frombuffer(raw, np.uint8).reshape(side, side, 3)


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
    """Gravity parabola through moving blobs that ends near frame ``target``.

    RANSAC over triples of blobs: y = a + b*dt + c*dt^2 and x = x0 + vx*dt with
    dt in seconds from the last blob. Returns the fit with its inlier mask and
    the longest run of frames it explains, or None.
    """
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


def fall_place(fall: dict, fps: float = MFPS) -> np.ndarray:
    """Entry and top of the flight, in picture fractions: (x_to, y_to, x_from, y_from)."""
    (x1, y1), (x2, y2) = fall_point(fall, max(fall["apex"], fall["start"] / fps)), fall_point(fall, fall["end"] / fps)
    return np.array([x2 / MW, y2 / MH, x1 / MW, y1 / MH])


def place_density(places, point, width: float = .06) -> float:
    """How usual a dive at ``point`` is for the recording (kernel density over surveyed dives)."""
    p = np.asarray(places, float).reshape(-1, 4)
    return float(np.mean(np.exp(-((p - point) ** 2).sum(1) / (2 * width * width)))) + 1e-3


def prefer(best: dict, other: dict | None, places=None, sure: float = 4.0):
    """Which of two simultaneous falls is the clip's dive: (main, alt or None, log place ratio or None).

    ``best`` already explains the motion best and ends closest to the usual
    time. Where dives of the recording usually happen settles it when one place
    is ``sure`` times more usual than the other; otherwise both are kept.
    """
    if other is None:
        return best, None, None
    if not places:
        return best, other, None
    ratio = float(np.log(place_density(places, fall_place(best)) / place_density(places, fall_place(other))))
    if ratio >= np.log(sure):
        return best, None, ratio
    if ratio <= -np.log(sure):
        return other, None, ratio
    return best, other, ratio


def moving(blobs: np.ndarray, frame: float, box, span: int = 2) -> float:
    """Share of ``box`` (small-frame pixels) covered by moving blobs around motion ``frame``."""
    if not len(blobs):
        return 0.0
    near = blobs[np.abs(blobs[:, 0] - frame) <= span]
    inside_box = (near[:, 1] >= box[0]) & (near[:, 1] <= box[2]) & (near[:, 2] >= box[1]) & (near[:, 2] <= box[3])
    area = max((box[2] - box[0]) * (box[3] - box[1]), 1.0)
    return float(near[inside_box, 5].sum() / (2 * span + 1) / area)


def iou(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / ((a[2]-a[0]) * (a[3]-a[1]) + (b[2]-b[0]) * (b[3]-b[1]) - w * h)


def cover(a, b) -> float:
    """Share of box ``a`` that box ``b`` overlaps."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / max((a[2]-a[0]) * (a[3]-a[1]), 1e-6)


def inside(box, boxes) -> bool:
    """A taller detection holds this one: only part of a body was found. A box
    many times larger is someone else close to the camera."""
    h = box[3] - box[1]
    return any(cover(box, o) > .8 and 1.15 * h < o[3]-o[1] < 2.5 * h for o in boxes)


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


def find_anchors(dets, times: dict, path_at, height: float, later, apex: float, keep: int = 3, sizes=SIZES,
                 motion=None, floor: float | None = None, side: int | None = None, square: int | None = None,
                 min_motion: float = 0.0):
    """People who may be the diver just before the flight, best first.

    Each is (frame, index, score). ``path_at(t)`` gives the fitted fall
    position, trusted from half a second before the top of the flight
    (``apex``). The diver stands upright where the rising part of that path
    starts, about 0.2 to 0.9 s before the top, at the height expected from
    gravity (``height``). A person still standing at the same place after the
    entry is not the diver, nor a box that is only part of a taller one.
    ``sizes`` bounds the box height relative to ``height``. ``motion(frame,
    box)``, when given, is the moving share of the box: the diver springs,
    someone standing next to the board does not; below ``min_motion`` a box is
    left out. Feet more than half a body below ``floor`` (the entry height)
    are in the water, not on a board. With ``side``, boxes cut by the edge of
    the square are left out; with ``square``, only those cut by its bottom and
    taller than half of it: someone close to the camera.
    """
    rise = [path_at(apex - u) for u in np.arange(0, .56, .05)]
    found = []
    for f in dets:
        t = times[f]
        if not (apex - .9 <= t <= apex - .1):
            continue
        for n, b in enumerate(dets[f]):
            w, h = b[2] - b[0], b[3] - b[1]
            if not (sizes[0] * height <= h <= sizes[1] * height) or h < .8 * w or inside(b, dets[f]):
                continue
            if below(b, floor) or (side is not None and cut(b, side)) or near_camera(b, square):
                continue
            if motion is not None and min_motion and motion(f, b) < min_motion:
                continue
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            dist = min(np.hypot(cx - px, cy - py) for px, py in rise) / max(h, .5 * height)
            if dist > .8 or stayed(b, later):
                continue
            score = 1 - dist + .3 * b[4] - .5 * min(1.0, abs(np.log(h / height / 1.1))) - .5 * abs(t - (apex - .45))
            score -= .3 * (h < 1.15 * w)  # crouched, seated or upside down
            if motion is not None:
                score += .4 * min(1.0, motion(f, b) / .25) - .2
            found.append((f, n, float(score)))
    found.sort(key=lambda a: -a[2])
    picked = []
    for f, n, score in found:
        b = dets[f][n]
        # One candidate per person: skip boxes that overlap a better one at a close time.
        if any(abs(times[f] - times[g]) < .35 and iou(b, dets[g][m]) > .45 for g, m, _ in picked):
            continue
        picked.append((f, n, score))
        if len(picked) == keep:
            break
    return picked


def cut(box, side: int) -> bool:
    return bool(box[0] < 2 or box[1] < 2 or box[2] > side - 2 or box[3] > side - 2)


def below(box, floor: float | None) -> bool:
    """Feet more than half a body below the entry: in the water or close to the camera.
    Half a body, because a diver on a near board stands lower in the picture than
    the entry further away."""
    return floor is not None and bool(box[3] - floor > .5 * (box[3] - box[1]))


def near_camera(box, square: int | None) -> bool:
    """Cut by the bottom of the square and taller than half of it."""
    return square is not None and bool(box[3] > square - 6 and box[3] - box[1] > .5 * square)


def lone_anchor(dets, times: dict, path_at, later, apex: float, reach: float = 1.5, motion=None,
                floor: float | None = None, side: int | None = None):
    """When gravity gives no usable scale: the one whole person of any size near the
    start of the rise, above the water, springing (``motion``) and gone after the
    entry, or nothing if there are several."""
    rise = [path_at(apex - u) for u in np.arange(0, .56, .05)]
    found = []
    for f in dets:
        if not (apex - .9 <= times[f] <= apex - .1):
            continue
        for n, b in enumerate(dets[f]):
            w, h = b[2] - b[0], b[3] - b[1]
            if h < 30 or h < .8 * w or b[4] < .3 or inside(b, dets[f]) or stayed(b, later):
                continue
            if below(b, floor) or (side is not None and cut(b, side)):
                continue
            if motion is not None and motion(f, b) < .1:
                continue
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            dist = min(np.hypot(cx - px, cy - py) for px, py in rise) / h
            if dist <= reach:
                found.append((f, n, float(.3 - .2 * dist + .2 * b[4])))
    found.sort(key=lambda a: -a[2])
    people = []
    for f, n, score in found:
        b = dets[f][n]
        if not any(np.hypot((b[0]+b[2]-o[0]-o[2]) / 2, (b[1]+b[3]-o[1]-o[3]) / 2) < .6 * max(b[3]-b[1], o[3]-o[1])
                   for o in (dets[g][m] for g, m, _ in people)):
            people.append((f, n, score))
    return people[:1] if len(people) == 1 else []


def follow_back(dets, images, order, start, others, times, height: float | None = None, max_gap: float = .8,
                busy_gap: float = .3):
    """Follow one person back in time from ``start`` = (frame, index).

    Never switches person: frames where nobody fits, where two people fit about
    as well, or where the best fit is someone who is still there after takeoff
    are skipped, and the track ends after ``max_gap`` seconds without a sure
    match, or ``busy_gap`` once someone else came close during that time.
    Returns the list of (frame, index), newest first, anchor included.
    """
    f0, n0 = start
    box = dets[f0][n0]
    seen = look(images[f0], box)
    track, last_t, sizes, alone = [start], times[f0], [box[3] - box[1]], True
    for f in order:
        if times[f] >= times[f0]:
            continue
        gap = last_t - times[f]
        if gap > (max_gap if alone else busy_gap):
            break
        cx, cy, h, w = (box[0]+box[2]) / 2, (box[1]+box[3]) / 2, box[3]-box[1], box[2]-box[0]
        # A walk covers about a body height a second; frames apart need a closer look.
        reach = (.25 + (2.2 if gap < .15 else 1.2) * gap) * max(h, w)
        usual = float(np.median(sizes[:8]))
        scored = []
        for m, cand in enumerate(dets[f]):
            dist = float(np.hypot((cand[0]+cand[2]) / 2 - cx, (cand[1]+cand[3]) / 2 - cy))
            ratio = (cand[3]-cand[1]) / max(h, 1)
            overlap = iou(box, cand)
            if (dist > reach and overlap < .3) or not (.55 < ratio < 1.8) or not (.6 < (cand[3]-cand[1]) / usual < 1.7):
                continue
            if height is not None and not (.4 * height <= cand[3] - cand[1] <= SIZES[1] * 1.1 * height):
                continue
            same = similar(seen, look(images[f], cand))
            if same < (.35 if gap < .15 else .5):
                continue
            scored.append((overlap + .6 * max(0.0, 1 - dist / reach) + .8 * same + .1 * cand[4], m, cand))
        scored.sort(key=lambda s: -s[0])
        crowd = sum(np.hypot((c[0]+c[2]) / 2 - cx, (c[1]+c[3]) / 2 - cy) < 2.5 * h for c in dets[f])
        if len(scored) > 1 and scored[1][0] > .85 * scored[0][0] and iou(scored[0][2], scored[1][2]) < .5:
            alone = False
            continue  # two people fit: wait until they part
        if not scored or any(iou(scored[0][2], o) > .5 for o in others):
            alone = alone and crowd == 0
            continue
        alone = crowd <= 1
        box, last_t = scored[0][2], times[f]
        sizes.append(box[3] - box[1])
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


def hidden(box, others) -> float:
    """Largest share of ``box`` behind another person; a much taller box (someone
    near the camera, whose box holds a lot of background) counts a quarter."""
    h = box[3] - box[1]
    return max((cover(box, o) * (.25 if o[3]-o[1] > 2.5 * h else 1) for o in others), default=0.0)


def neighbour(box, other) -> bool:
    """``other`` is someone of about the same size within a body width or so of ``box``."""
    h, w = box[3] - box[1], box[2] - box[0]
    near = abs((box[0]+box[2]) / 2 - (other[0]+other[2]) / 2) < max(w, .45 * h) * 1.2
    level = abs((box[1]+box[3]) / 2 - (other[1]+other[3]) / 2) < .5 * h
    return bool(near and level and .6 < (other[3] - other[1]) / max(h, 1) < 1.6 and other[4] >= .3)


def box_quality(box, others, side: int) -> float:
    """How usable a person box is as an identity crop, 0..1 (0: not at all).

    Upright and whole is best; crouched, seated or arms-in-the-air boxes, boxes
    cut by the edge of the square, partly hidden by someone else, small or
    unsure ones count less.
    """
    w, h = box[2] - box[0], box[3] - box[1]
    if h < 36 or w < 8:
        return 0.0
    q = float(np.clip(.35 + .65 * (h / w - .8) / .7, .35, 1.0))
    q *= .55 ** int((box[0] < 2) + (box[1] < 2) + (box[2] > side - 2) + (box[3] > side - 2))
    q *= max(0.0, 1 - 2 * hidden(box, others))
    q *= min(1.0, .5 + float(box[4])) * min(1.0, h / 72) ** .5
    return float(q)


def choose(track, dets, times, side: int, count: int, takeoff: float, floor: float = .25, good_q: float = .5):
    """Usable boxes spread across the approach, best of each stretch of time.

    Returns (frame, index, quality), oldest first. Boxes after the takeoff, or
    below ``floor`` quality, are left out; the jump itself (last 0.4 s) counts
    less and is left out when the approach has enough good frames. Weaker boxes
    are only used when there are not enough good ones.
    """
    good = []
    for f, n in track:
        if times[f] > takeoff + .1:
            continue
        b = dets[f][n]
        q = box_quality(b, [o for m, o in enumerate(dets[f]) if m != n], side)
        if times[f] > takeoff - .4:
            q *= .7
        if q >= floor and b[4] >= .2:
            good.append((times[f], q, f, n))
    calm = [g for g in good if g[0] <= takeoff - .4]
    if sum(g[1] >= good_q for g in calm) >= 3:
        good = calm
    best = [g for g in good if g[1] >= good_q]
    if len(best) >= min(count, 5):
        good = best
    good.sort()
    if len(good) > count:
        edges = np.linspace(good[0][0], good[-1][0] + 1e-6, count + 1)
        picks = [max(stretch, key=lambda g: g[1]) for a, b in zip(edges[:-1], edges[1:])
                 if (stretch := [g for g in good if a <= g[0] < b])]
        for g in sorted(good, key=lambda g: -g[1]):
            if len(picks) >= count:
                break
            if all(abs(g[0] - p[0]) >= .2 for p in picks):
                picks.append(g)
        good = sorted(picks)
    return [(f, n, round(float(q), 3)) for _, q, f, n in good]


def confidence(fall, ambiguous: bool, anchor_score, picks, track, standing: float, hide: float = 0.0,
               loose: bool = False, spring: float | None = None) -> float:
    """How sure the crops show the diver of this clip, in 0..1 (heuristic)."""
    if fall is None or not picks:
        return 0.0
    conf = min(1.0, fall["n"] / 25) * .25 + np.clip(anchor_score, 0, 1.3) / 1.3 * .3
    conf += min(1.0, len(track) / 20) * .2 + min(1.0, len(picks) / 5) * .15
    conf += .1 * float(np.clip(1 - abs(np.log(max(standing, 1e-3))), 0, 1))
    conf *= 1 - min(.5, hide)
    if ambiguous:
        conf *= .6
    if loose:
        conf *= .7
    if spring is not None:  # the anchor hardly moved at takeoff: maybe a bystander
        conf *= .85 + .15 * min(1.0, spring / .2)
    return round(float(np.clip(conf, 0, 1)), 3)


def detect(model, images, size: int, device: str, batch: int = 8):
    found = []
    for i in range(0, len(images), batch):
        for result in model.predict(images[i:i+batch], imgsz=size, conf=.15, iou=.6, classes=[0], device=device, verbose=False):
            found.append(np.c_[result.boxes.xyxy.cpu().numpy(), result.boxes.conf.cpu().numpy()])
    return found


def subject(path: Path, model, fall: dict, clock: tuple, count: int, device: str, debug: dict | None = None,
            blobs: np.ndarray | None = None) -> dict:
    """Crops of the person who made ``fall``: index fields, with the images under ``crops``.

    ``clock`` is (m0, hit, start, total): start of the motion frames, detector
    hit, first and end of the window, in seconds from the start of the file.
    """
    m0, hit, start, total = clock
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
    t_top, t_off = m0 + top_t, m0 + takeoff_t
    first = max(start, t_off - APPROACH)
    last = min(total - .05, fall_end + 1.3)
    images = list(crops_at(path, first, last - first, (x0, y0, side)))
    times = {f: first + f / FPS for f in range(len(images))}
    near = [f for f in times if t_off - 1.0 <= times[f] <= t_top + .1]
    # The approach every other frame, its older part every third frame.
    approach = [f for f in times if times[f] < t_off - 1.0
                and round((t_off - 1.0 - times[f]) * FPS) % (2 if times[f] >= t_off - 4.3 else 3) == 0]
    later = [f for f in times if times[f] >= fall_end + .4][::3][:3]
    wanted = sorted(set(near + approach + later))
    found = detect(model, [images[f] for f in wanted], 640, device)
    dets = dict(zip(wanted, found, strict=True))
    after = [dets[f] for f in later]
    local = {f: dets[f] for f in near + approach}

    def path_roi(t):
        x, y = path_full(t)
        return x - x0, y - y0

    item = {
        "fall_start": round(m0 + fall["start"] / MFPS - hit, 3), "fall_end": round(fall_end - hit, 3),
        "fall_top": round(t_top - hit, 3), "fall_frames": int(fall["n"]),
        "fall_from": [round(tx / WIDTH, 4), round(ty / HEIGHT, 4)],
        "fall_to": [round(path_full(fall_end)[0] / WIDTH, 4), round(path_full(fall_end)[1] / HEIGHT, 4)],
        "expected_height": round(height / HEIGHT, 4), "ambiguous": False,
    }
    def motion(f, b):
        return moving(blobs, (times[f] - m0) * MFPS, [(b[0] + x0) / K, (b[1] + y0) / K, (b[2] + x0) / K, (b[3] + y0) / K])

    spring = motion if blobs is not None else None
    # Without a usable scale, feet well below the entry are someone in the water or close to the camera.
    floor = path_roi(fall_end)[1]
    before = {f: local[f] for f in near}
    anchors = find_anchors(before, times, path_roi, height, after, t_top, motion=spring, square=side)
    gate = height
    if not anchors:
        # The fall underestimates the scale of some divers close to the camera.
        anchors = find_anchors(before, times, path_roi, height, after, t_top, sizes=(SIZES[1], 5.0), motion=spring,
                               floor=floor, side=side, min_motion=.1)
        if not anchors:
            anchors = lone_anchor(before, times, path_roi, after, t_top, motion=spring, floor=floor, side=side)
        gate, item["loose_scale"] = None, True
    if debug is not None:
        debug.update(images=images, times=times, dets=local, roi=(x0, y0, side), fall=fall, m0=m0, hit=hit,
                     height=height, t_top=t_top, t_off=t_off, path_roi=path_roi, after=after, anchors=anchors)
    if not anchors:
        return {"n": 0, "why": "no_anchor", "tracked": 0, "subject_conf": 0.0, **item}
    order = sorted(local, key=lambda f: -times[f])
    others = [b for boxes in after for b in boxes]
    tries = []
    for anchor in anchors:
        track = follow_back(local, images, order, anchor[:2], others, times, gate)
        picks = choose(track, local, times, side, count, t_off)
        tries.append((anchor[2] + .3 * min(sum(q for *_, q in picks), 4) / 4, anchor, track, picks))
    tries.sort(key=lambda r: -r[0])
    _, anchor, track, picks = tries[0]
    # Two different people explain the fall about as well: say so. A runner-up
    # whose track meets the chosen one is the same person at another moment.
    for score2, _, track2, picks2 in tries[1:]:
        if len(picks2) >= 3 and score2 > tries[0][0] - .15 and not same_person(track, track2, local):
            item["ambiguous"] = True
    ab = local[anchor[0]][anchor[1]]
    if any(neighbour(ab, o) for m, o in enumerate(local[anchor[0]]) if m != anchor[1]):
        item["ambiguous"] = True  # someone else stands right next to the diver at takeoff
    if debug is not None:
        debug.update(tries=tries, track=track, picks=[p[:2] for p in picks])
    crops, boxes, hide = [], [], []
    for f, n, _ in picks:
        b = local[f][n]
        w, h = b[2]-b[0], b[3]-b[1]
        x1, y1 = max(0, int(b[0] - .15 * w)), max(0, int(b[1] - .08 * h))
        x2, y2 = min(side, int(b[2] + .15 * w)), min(side, int(b[3] + .08 * h))
        crops.append(images[f][y1:y2, x1:x2])
        boxes.append([round(times[f] - hit, 3), round(float(b[0] + x0), 1), round(float(b[1] + y0), 1),
                      round(float(b[2] + x0), 1), round(float(b[3] + y0), 1), round(float(b[4]), 2)])
        hide.append(hidden(b, [o for m, o in enumerate(local[f]) if m != n]))
    stand = [local[f][n] for f, n, _ in picks]
    standing = float(np.median([b[3]-b[1] for b in stand])) / height if stand else 0.0
    overlap = float(np.median(hide)) if hide else 0.0
    spring_share = motion(anchor[0], ab) if blobs is not None else None
    return {
        "n": len(picks), "boxes": boxes, "quality": [q for *_, q in picks], "tracked": len(track), **item,
        "takeoff_box": [round(float(v), 1) for v in (ab[0] + x0, ab[1] + y0, ab[2] + x0, ab[3] + y0)],
        "feet": [round(float(np.median([(b[0]+b[2]) / 2 for b in stand]) + x0) / WIDTH, 4),
                 round(float(np.median([b[3] for b in stand]) + y0) / HEIGHT, 4)] if stand else None,
        "height": round(float(np.median([b[3]-b[1] for b in stand])) / HEIGHT, 4) if stand else None,
        "overlap": round(overlap, 3), "anchor_score": round(float(anchor[2]), 3),
        "anchor_motion": None if spring_share is None else round(spring_share, 3),
        "subject_conf": confidence(fall, item["ambiguous"], anchor[2], picks, track, standing, overlap, gate is None,
                                   spring_share),
        **({"why": "few_upright"} if len(picks) < 3 else {}),
        "crops": crops,
    }


def write_crops(folder: Path, crops) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.jpg"):
        old.unlink()
    for k, image in enumerate(crops):
        cv2.imwrite(str(folder / f"{k}.jpg"), image, [cv2.IMWRITE_JPEG_QUALITY, 96])


def process(path: Path, model, output: Path | None, count: int, device: str, offset: float | None = None,
            debug: dict | None = None, places=None):
    """Write crops for one window. With no output, only report when and where the fall ends.

    When two falls happen at the same time and ``places`` (surveyed dives of
    the recording) cannot tell which is usual, the other one's crops go to
    ``<id>/alt/`` and its fields under ``alt``.
    """
    total = duration(path)
    start = max(0.0, total - SPAN)
    hit = total - POST
    end = hit + (offset if offset is not None else 0.0)
    m0 = max(0.0, end - 3.0)
    small = grey(path, m0, 3.6)
    if len(small) < MFPS:
        return None
    blobs = motion_blobs(small)
    fall, other = falls(blobs, (end - m0) * MFPS) if offset is not None else (fit_fall(blobs, (end - m0) * MFPS, tries=2000), None)
    if fall is None:
        return {"n": 0, "why": "no_descent"}
    if output is None:
        return {"fall_end": round(m0 + fall["end"] / MFPS - hit, 3), "place": fall_place(fall).round(4).tolist()}
    main, alt, ratio = prefer(fall, other, places)
    clock = (m0, hit, start, total)
    item = subject(path, model, main, clock, count, device, debug, blobs)
    item["ambiguous"] = bool(item["ambiguous"] or alt is not None)
    if other is not None:
        item["rival"] = {"dt": round((other["end"] - fall["end"]) / MFPS, 3), "place": None if ratio is None else round(ratio, 2),
                         "swapped": main is other}
        if alt is None:  # settled by place, still less sure
            item["subject_conf"] = round(item["subject_conf"] * .85, 3)
        else:
            item["subject_conf"] = round(item["subject_conf"] * .6, 3)
    folder = output / path.stem
    write_crops(folder, item.pop("crops", []))
    second = subject(path, model, alt, clock, count, device, blobs=blobs) if alt is not None else None
    if second is not None and second["n"]:
        write_crops(folder / "alt", second.pop("crops"))
        second["subject_conf"] = round(second["subject_conf"] * .6, 3)
        item["alt"] = {k: v for k, v in second.items() if k != "ambiguous"}
    elif (folder / "alt").exists():
        write_crops(folder / "alt", [])
    return item


def survey(rows, args, offsets: dict, places: dict, model) -> None:
    """Time the fall on some windows per recording, then note where those falls are."""
    for video in sorted({r["video"] for r in rows} - set(offsets), key=int):
        own = [r for r in rows if r["video"] == video]
        ends = []
        for row in own[::max(1, len(own) // args.survey)][:args.survey]:
            item = process(args.windows / f"{row['id']}.mp4", model, None, args.count, args.device)
            if item and "fall_end" in item:
                ends.append(item["fall_end"])
        if len(ends) >= 4:
            # The densest half second, not the median: other dives spread the tails.
            ends = np.asarray(ends)
            best = max(ends, key=lambda e: int((np.abs(ends - e) <= .25).sum()))
            offsets[video] = round(float(np.median(ends[np.abs(ends - best) <= .25])), 3)
    for video in sorted({r["video"] for r in rows} & set(offsets) - set(places), key=int):
        own = [r for r in rows if r["video"] == video]
        spots = []
        for row in own[::max(1, len(own) // args.survey)][:args.survey]:
            item = process(args.windows / f"{row['id']}.mp4", model, None, args.count, args.device, offsets[video])
            if item and "place" in item and abs(item["fall_end"] - offsets[video]) <= .4:
                spots.append(item["place"])
        if len(spots) >= 4:
            places[video] = spots


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--windows", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--device", default="mps")
    parser.add_argument("--shard", default="0/1")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--videos", help="only these recordings, comma separated")
    parser.add_argument("--survey", type=int, default=0,
                        help="time the fall (offsets.json) and note where dives happen (places.json) on this many windows "
                             "per recording, then stop")
    args = parser.parse_args()
    os.umask(0o077)
    cv2.setNumThreads(2)
    import torch
    torch.set_num_threads(3)
    from ultralytics import YOLO

    model = YOLO(str(args.weights))
    part, parts = map(int, args.shard.split("/"))
    args.output.mkdir(parents=True, exist_ok=True)
    with args.rows.open(newline="") as source:
        rows = [r for r in csv.DictReader(source) if (args.windows / f"{r['id']}.mp4").exists()]
    if args.videos:
        rows = [r for r in rows if r["video"] in args.videos.split(",")]
    rows.sort(key=lambda r: (-int(r["video"]), int(r["id"])))
    timing, where = args.output / "offsets.json", args.output / "places.json"
    places = json.loads(where.read_text()) if where.exists() else {}
    if args.survey:
        offsets = json.loads(timing.read_text()) if timing.exists() else {}
        survey(rows, args, offsets, places, model)
        timing.write_text(json.dumps(offsets))
        where.write_text(json.dumps(places))
        print(json.dumps({"recordings_timed": len(offsets), "recordings_placed": len(places)}))
        return
    offsets = json.loads(timing.read_text())
    index = args.output / f"index-{part}.jsonl"
    done = {json.loads(line)["id"] for line in index.open()} if index.exists() else set()
    rows = [r for r in rows if int(r["id"]) % parts == part and int(r["id"]) not in done and r["video"] in offsets]
    if args.limit:
        rows = rows[:args.limit]
    found = 0
    with index.open("a") as out:
        for row in rows:
            try:
                item = process(args.windows / f"{row['id']}.mp4", model, args.output, args.count, args.device,
                               offsets[row["video"]], places=places.get(row["video"]))
            except (subprocess.CalledProcessError, ValueError, cv2.error):
                item = None
            item = {"id": int(row["id"]), "video": int(row["video"]), **(item or {"n": 0, "why": "unreadable"})}
            found += item["n"] > 0
            print(json.dumps(item, default=float), file=out, flush=True)
    print(json.dumps({"processed": len(rows), "with_crops": found}))


if __name__ == "__main__":
    main()
