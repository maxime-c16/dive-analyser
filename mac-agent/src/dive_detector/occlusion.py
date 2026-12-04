"""Measure whether the crossing zones are hidden by a foreground object."""

import cv2
import numpy as np

from .camera_match import SIZE as FRAME_SIZE


SAMPLE_STEP = 3
# Require agreement on both sides of the event, including the frame that
# triggered the proposal. A diver or spectator passing briefly can stay visible.
HALF_WINDOW = 6
THRESHOLD = 0.95
FOREGROUND_THRESHOLD = 0.50
TILE = 8
GRID = 10
SIZE = TILE * GRID
SCALE = FRAME_SIZE // SIZE
KERNEL = np.ones((3, 3), dtype=np.uint8)


def reduced(frame):
    return cv2.resize(frame, (SIZE, SIZE), interpolation=cv2.INTER_AREA)


def tiles(frame):
    cells = frame.reshape(GRID, TILE, GRID, TILE).transpose(0, 2, 1, 3)
    return cells.reshape(GRID * GRID, TILE * TILE).astype(np.float32)


class Occlusion:
    def __init__(self, background, lanes, valid_pixels=None):
        self.background = reduced(background) if background is not None else None
        self.reference = tiles(self.background) if background is not None else None
        self.lanes = []
        self.zones = [
            (slice(upper // SCALE, lower // SCALE + 1), slice(left // SCALE, right // SCALE))
            for left, right, upper, lower in lanes
        ]
        if self.reference is None:
            return

        # A reduced sample is valid only when all contributing pixels are in
        # frame. This keeps interpolation and warp borders out of the model.
        self.valid = (
            reduced(valid_pixels) == 255 if valid_pixels is not None
            else np.ones((SIZE, SIZE), dtype=bool)
        )
        self.reference -= self.reference.mean(axis=1, keepdims=True)
        self.energy = np.linalg.norm(self.reference, axis=1)
        reliable = self.energy >= 7 * TILE
        if valid_pixels is not None:
            reliable &= tiles(self.valid).min(axis=1) == 1
        self.reliable = reliable
        coords = (np.arange(GRID) * TILE + TILE / 2) * SCALE
        for left, right, upper, lower in lanes:
            rows = (coords >= upper - 24) & (coords <= lower + 24)
            cols = (coords >= left) & (coords < right)
            indices = np.flatnonzero(reliable & (rows[:, None] & cols[None, :]).ravel())
            if len(indices) >= 3:
                self.lanes.append(indices)
        # Require evidence for every crossing zone before dropping an event.
        if len(self.lanes) != len(lanes):
            self.lanes = []

    def score(self, frame, source):
        # A near-uniform image contains no crossing signal. This also handles a
        # pale towel or wall and does not rely on the foreground being black.
        if int(np.ptp(source[::SCALE, ::SCALE])) <= 16:
            return 1.0, 1.0, 1.0, 1.0
        if not self.lanes:
            return 0.0, 0.0, 0.0, 0.0

        small = reduced(frame)
        cells = tiles(small)
        cells -= cells.mean(axis=1, keepdims=True)
        energy = np.linalg.norm(cells, axis=1)
        correlation = (cells * self.reference).sum(axis=1) / np.maximum(energy * self.energy, 1)
        different = correlation < 0.30
        frame_loss = np.mean(different[self.reliable])
        zone_loss = min(np.mean(different[indices]) for indices in self.lanes)
        return 0.0, float(frame_loss), float(zone_loss), self.foreground(small)

    def foreground(self, frame):
        delta = frame.astype(np.int16) - self.background
        offset = np.median(delta[self.valid])
        mask = (np.abs(delta - offset) > 24) & self.valid
        motion = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, KERNEL)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(motion, connectivity=8)
        best = 0.0
        for index in range(1, count):
            _, _, width, height, area = stats[index]
            if width < SIZE * 0.18 or height < SIZE * 0.46 or area < SIZE**2 * 0.05:
                continue
            covered = min(np.mean(labels[zone] == index) for zone in self.zones)
            best = max(best, float(covered))
        return best


def event_score(scores, frame):
    # Missing evidence at the edge of a segment is treated as visible.
    left, right = frame - HALF_WINDOW, frame + HALF_WINDOW + 1
    if left < 0 or right > len(scores):
        return 0.0, 0.0, 0.0, 0.0
    return tuple(np.min(scores[left:right], axis=0))


def is_obstructed(uniform, scene_loss, zone_loss, foreground):
    return max(uniform, min(scene_loss, zone_loss)) >= THRESHOLD or foreground >= FOREGROUND_THRESHOLD
