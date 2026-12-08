"""Find the diver in a detected clip and cut a small portrait card of them.

A clip shows many people: coaches, swimmers, the next diver waiting. The
diver is the one who falls. The longest downward chain of person boxes
around the detection is the flight; walking that chain back for about a
second reaches the take-off, where the diver is upright, sharp and alone at
the board tip. Walking further back drifts onto bystanders, so the walk is
short on purpose.

The card is that take-off crop. A reviewer recognises the diver from it at a
glance, without playing the clip. The descriptor (swimsuit and skin colours
by body band, plus where and how tall the diver stood) only orders cards so
that look-alikes sit together; it is not an identity.
"""
from __future__ import annotations

import cv2
import numpy as np

FPS = 10
# Decoded window around the detection: enough for the take-off and the fall,
# whichever of the two the detector fired on.
BEFORE_S = 2.4
AFTER_S = 2.2
FALL_BEFORE = 9  # frames before the detection a fall may start
FALL_AFTER = 22
WALK_BACK = 12  # frames: about one second before the fall
MIN_FALL = 0.10  # of the frame height
CARD_HEIGHT = 360
MIN_CROP_HEIGHT = 110
WIDE_SIZE = (202, 360)
BANDS = ((0.0, 0.25), (0.25, 0.45), (0.45, 0.62), (0.62, 1.0))  # head, torso, hips, legs
DESCRIPTOR_SIZE = len(BANDS) * 72 + 3


def _centre(box):
    return np.array([(box[0] + box[2]) / 2, (box[1] + box[3]) / 2])


def _area(box):
    return max(1.0, (box[2] - box[0]) * (box[3] - box[1]))


def _span(box):
    return max(box[2] - box[0], box[3] - box[1])


def _iou(a, b):
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    return inter / (_area(a) + _area(b) - inter)


def fall_chain(detections, hit):
    """Clearest downward run of person boxes around the detection: [(frame, box)], pixels fallen."""
    chains = []
    for frame in range(max(0, hit - FALL_BEFORE), min(len(detections), hit + FALL_AFTER)):
        fresh = []
        for box in detections[frame]:
            best = (0.0, [(frame, box)])
            for drop, chain in chains:
                last_frame, last = chain[-1]
                gap = frame - last_frame
                if not 1 <= gap <= 2:
                    continue
                size = np.sqrt(_area(last))
                dx, dy = _centre(box) - _centre(last)
                if (
                    0.12 * size * gap < dy < 2.2 * size * gap
                    and abs(dx) < 0.9 * size * gap
                    and 0.3 < _area(box) / _area(last) < 3.3
                    and drop + dy > best[0]
                ):
                    best = (drop + dy, chain + [(frame, box)])
            fresh.append(best)
        chains += fresh
    # Two people can fall in one clip (a far platform behind the near boards).
    # The camera is aimed at the near one: weigh the fall by the body size.
    best = max(chains, key=lambda c: c[0] * max(_span(b) for _, b in c[1]), default=(0.0, []))
    return best[1], best[0]


def walk_back(detections, chain):
    """Follow the diver from the start of the fall back to the take-off."""
    path = list(chain)
    start = chain[0][0]
    # Whoever still stands in place once the diver is in the air is someone else.
    others = [box for boxes in detections[min(len(detections) - 1, start + 2):] for box in boxes]
    body = max(_span(box) for _, box in chain)
    frame, box = path[0]
    while frame > max(0, start - WALK_BACK):
        found = None
        for gap in (1, 2, 3):
            earlier = frame - gap
            if earlier < 0:
                break
            reach = (0.55 + 0.25 * gap) * np.sqrt(_area(box))
            nearest = None
            for other in detections[earlier]:
                if not 0.4 * body < _span(other) < 1.9 * body:
                    continue
                if not 0.3 < _area(other) / _area(box) < 3.3:
                    continue
                if any(_iou(other, still) > 0.55 for still in others):
                    continue
                distance = float(np.hypot(*(_centre(other) - _centre(box))))
                if distance < reach and (nearest is None or distance < nearest[0]):
                    nearest = (distance, other)
            if nearest is not None:
                found = (earlier, nearest[1])
                break
        if found is None:
            break
        path.insert(0, found)
        frame, box = found
    return path


def find_diver(detections, hit, frame_height):
    """Take-off boxes of the diver, best first, or [] when no clear fall is visible."""
    chain, drop = fall_chain(detections, hit)
    if len(chain) < 2 or drop < MIN_FALL * frame_height or drop < max(_span(b) for _, b in chain):
        return []
    path = walk_back(detections, chain)
    before = [(f, b) for f, b in path if f < chain[0][0]]
    upright = [(f, b) for f, b in before if (b[3] - b[1]) > 1.5 * (b[2] - b[0])]
    picks = upright or before or path[:2]
    return sorted(picks, key=lambda fb: -(fb[1][3] - fb[1][1]) * fb[1][4])[:3]


def _crop(frame, box):
    height, width = frame.shape[:2]
    pad_x, pad_y = (box[2] - box[0]) * 0.10, (box[3] - box[1]) * 0.05
    x1, y1 = int(max(0, box[0] - pad_x)), int(max(0, box[1] - pad_y))
    x2, y2 = int(min(width, box[2] + pad_x)), int(min(height, box[3] + pad_y))
    return frame[y1:y2, x1:x2]


def _colours(crop):
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    height, width = crop.shape[:2]
    parts = []
    for top, bottom in BANDS:
        band = hsv[int(top * height):max(int(top * height) + 1, int(bottom * height)), int(0.25 * width):max(int(0.25 * width) + 1, int(0.75 * width))]
        hist = cv2.calcHist([band], [0, 1, 2], None, [8, 3, 3], [0, 180, 0, 256, 0, 256]).ravel()
        parts.append(np.sqrt(hist / max(float(hist.sum()), 1.0)))
    return np.concatenate(parts)


def _jpeg(image) -> bytes:
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 84])
    if not ok:
        raise ValueError("Could not encode the diver card")
    return data.tobytes()


def build_card(frames, detections, hit):
    """Return {"kind", "jpeg", "descriptor"} for one clip.

    kind "diver": tight take-off crop with a descriptor. kind "wide": no clear
    fall was found, so the whole frame just before the detection is kept and
    the reviewer plays the clip as before.
    """
    if not frames:
        raise ValueError("No frames decoded for the diver card")
    height, width = frames[0].shape[:2]
    hit = max(0, min(int(hit), len(frames) - 1))
    # A far-away diver gives a crop too small to recognise anyone: keep the wide frame.
    picks = [(f, b) for f, b in find_diver(detections, hit, height) if _crop(frames[f], b).shape[0] >= MIN_CROP_HEIGHT]
    if not picks:
        wide = cv2.resize(frames[max(0, hit - 8)], WIDE_SIZE, interpolation=cv2.INTER_AREA)
        return {"kind": "wide", "jpeg": _jpeg(wide), "descriptor": None}
    crops = [_crop(frames[f], b) for f, b in picks]
    best = crops[0]
    scale = min(1.0, CARD_HEIGHT / best.shape[0])
    card = cv2.resize(best, (max(1, round(best.shape[1] * scale)), max(1, round(best.shape[0] * scale))), interpolation=cv2.INTER_AREA)
    boxes = np.array([b for _, b in picks], dtype=float)
    stance = [
        float(np.median((boxes[:, 0] + boxes[:, 2]) / 2) / width),
        float(np.median(boxes[:, 3]) / height),
        float(np.median(boxes[:, 3] - boxes[:, 1]) / height),
    ]
    descriptor = np.concatenate([np.mean([_colours(c) for c in crops], axis=0), stance])
    return {"kind": "diver", "jpeg": _jpeg(card), "descriptor": [round(float(v), 4) for v in descriptor]}
