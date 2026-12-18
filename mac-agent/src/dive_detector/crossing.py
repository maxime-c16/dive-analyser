"""Propose review clips from downward crossings and nearby sound changes."""

import subprocess
import sys
from bisect import bisect_right
from pathlib import Path

import cv2
import numpy as np
from scipy.ndimage import maximum_filter1d, median_filter
from scipy.signal import find_peaks

from .camera_match import SIZE
from .forest import probabilities
from .occlusion import SAMPLE_STEP, event_score, is_obstructed

FPS = 15
CHUNK_SECONDS = 300
CAMERAS = Path(__file__).with_name("crossing_cameras.json")
VISUAL_THRESHOLDS = {"snmt-oct04": 10.0, "f0s003-visual": 9.0}
STABLE_VISUAL_THRESHOLDS = {
    "snmt-nov25": 10.0,
    "insep-platform-nov10": 9.0,
    "snmt-nov14": 10.0,
    "snmt-dec05-portrait-wide": 7.0,
    "snmt-dec05-portrait-boards": 8.0,
    "dec06-raised-railing": 8.0,
    "insep-water-level": 10.0,
}


def video_signal(command, lanes, *, stable_camera=False, alignment=None, occlusion=None):
    rows = [[] for _ in lanes]
    moving = []
    previous = None
    coverage = []
    with subprocess.Popen(command, stdout=subprocess.PIPE) as decoder:
        while frame_bytes := decoder.stdout.read(SIZE * SIZE):
            source = np.frombuffer(frame_bytes, np.uint8).reshape(SIZE, SIZE)
            frame = source
            if alignment is not None:
                frame = cv2.warpPerspective(frame, alignment, (SIZE, SIZE))
            if occlusion is not None:
                # Sample the small background model at 5 Hz in the same decode.
                score = occlusion.score(frame, source) if len(coverage) % SAMPLE_STEP == 0 else coverage[-1]
                coverage.append(score)
            motion = cv2.absdiff(frame, previous if previous is not None else frame)
            previous = frame
            if stable_camera:
                moving.append(np.mean(motion[::4, ::4] > 12) > 0.18)
            motion = cv2.blur(motion, (5, 3))
            for samples, (left, right, upper, lower) in zip(rows, lanes):
                samples.append(
                    np.stack(
                        [
                            motion[y - 2 : y + 3, left:right].max(axis=0)
                            for y in (upper, lower)
                        ]
                    )
                )
        if decoder.wait():
            raise RuntimeError("FFmpeg could not decode the video.")
    if previous is None:
        raise ValueError("No frames in the requested interval.")
    # A camera move can inflate the noise floor of the whole chunk. Leave a
    # short margin around broad motion so it also cannot generate a crossing.
    static = ~maximum_filter1d(np.asarray(moving), 9) if stable_camera else None
    signals = []
    for samples in rows:
        motion = np.asarray(samples, dtype=np.float32)
        if static is not None and not static.any():
            signals.append(np.zeros(len(motion), dtype=np.float32))
            continue
        baseline = motion if static is None else motion[static]
        motion /= np.maximum(np.percentile(baseline, 90, axis=0), 4)
        if static is not None:
            motion[~static] = 0
        upper = maximum_filter1d(motion[:, 0], 21, axis=1)
        earlier = np.zeros_like(upper)
        for lag in range(1, 9):
            np.maximum(earlier[lag:], upper[:-lag], out=earlier[lag:])
        signals.append(np.sqrt(np.max(earlier * motion[:, 1], axis=1)))
    return np.asarray(signals), np.asarray(coverage, dtype=np.float32)


def audio_features(command):
    audio = np.frombuffer(subprocess.check_output(command), np.int16)
    if not len(audio):
        raise ValueError("This detector requires a synchronized audio track.")
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(audio, (0, 1024)), 1024)[
        ::800
    ]
    frequencies = np.fft.rfftfreq(1024, 1 / 12000)
    power = np.abs(np.fft.rfft(frames * np.hanning(1024))) ** 2
    levels = np.column_stack(
        [
            np.log1p(power[:, (frequencies >= lo) & (frequencies < hi)].mean(axis=1))
            for lo, hi in [(125, 400), (400, 1000), (1000, 2200), (2200, 5700)]
        ]
    )
    levels -= median_filter(levels, (75, 1), mode="nearest")
    return levels / np.maximum(1, np.percentile(levels, 85, axis=0))


def decode_command(ffmpeg, video, start, duration):
    command = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-ss",
        str(start),
        "-i",
        str(video),
        "-t",
        str(duration),
    ]
    return command


def crossing_strength(command, lanes, *, stable_camera, alignment, profiles, occlusion):
    for index, (input_options, filters) in enumerate(profiles):
        try:
            return video_signal(
                command[:4] + input_options + command[4:] + [
                    "-map", "0:v:0", "-vf", filters, "-pix_fmt", "gray", "-f", "rawvideo", "-"
                ],
                lanes,
                stable_camera=stable_camera,
                alignment=alignment,
                occlusion=occlusion,
            )
        except (RuntimeError, ValueError):
            if index + 1 == len(profiles):
                raise
            print("Video decoder failed; using the next decoder for this recording.", file=sys.stderr)
    raise RuntimeError("No decoder available.")


def audio_bands(command):
    return audio_features(
        command + ["-map", "0:a:0", "-ac", "1", "-ar", "12000", "-f", "s16le", "-"]
    )


def audiovisual_features(command, gate, bands=None):
    if bands is None:
        bands = audio_bands(command)
    if abs(len(gate) - len(bands)) > FPS:
        raise ValueError("Audio and video durations differ by more than a second.")
    n = min(len(gate), len(bands))
    gate = gate[:n]
    strength = np.log1p(gate)
    rows = np.column_stack(
        [strength, strength - np.log1p(median_filter(gate, 75)), bands[:n]]
    )
    rows = np.pad(rows, ((30, 30), (0, 0)), mode="edge")
    return np.column_stack(
        [
            np.maximum.reduce([rows[30 + i : 30 + i + n] for i in range(lo, hi)])
            for lo, hi in [(-22, -10), (-10, -4), (-4, 1), (1, 6), (6, 14), (14, 24)]
        ]
    )


def pick_peaks(scores, first, threshold, spacing, delay=0):
    peaks = find_peaks(np.pad(scores, 1), height=threshold, distance=spacing)[0] - 1
    return [((first + i) / FPS + delay, scores[i]) for i in peaks]


# Opt-in multi-lane recovery. The combined gate keeps one proposal per
# `spacing`, so two divers leaving separate boards less than ~2 s apart produce
# one clip. Lanes can overlap, or one descent can cross several stacked lanes a
# few frames apart, so a lane peak near an existing proposal is kept only when
# each lane is quiet at the other lane's moment.
LANE_MIN_GAP = 8  # frames (~0.5 s): closer peaks are one descent
LANE_WINDOW = 4  # frames either side of a peak when reading another lane
LANE_CROSS_RATIO = 0.5  # another lane at least this strong sees the same descent
LANE_STRENGTH_RATIO = 0.25  # a much weaker lane peak next to an event is an echo


def _lane_level(signals, lane, frame):
    row = signals[lane]
    return float(row[max(0, frame - LANE_WINDOW) : frame + LANE_WINDOW + 1].max(initial=0))


def lane_of(signals, frame):
    """The lane with the strongest crossing at this frame."""
    return int(np.argmax([_lane_level(signals, k, frame) for k in range(len(signals))]))


def distinct_lane_events(signals, frame, lane, other_frame, other_lane):
    """True only when two peaks clearly come from different descents."""
    if other_lane is None or other_lane == lane or abs(frame - other_frame) < LANE_MIN_GAP:
        return False
    own = _lane_level(signals, lane, frame)
    other = _lane_level(signals, other_lane, other_frame)
    if own <= 0 or other <= 0 or own < LANE_STRENGTH_RATIO * other:
        return False
    return (
        _lane_level(signals, other_lane, frame) < LANE_CROSS_RATIO * own
        and _lane_level(signals, lane, other_frame) < LANE_CROSS_RATIO * other
    )


def independent_lane_peaks(lane_votes, signals, kept, threshold, spacing):
    """Return extra (frame, score, lane) peaks that the combined gate merged away.

    `lane_votes` holds one score row per lane, on the same scale as the combined
    proposals. `signals` holds the per-lane visual crossing strength used to
    decide whether two peaks are the same descent. `kept` lists the existing
    proposals as (frame, lane); lane None blocks every peak within `spacing`.
    """
    if len(lane_votes) < 2:
        return []
    candidates = []
    for lane, votes in enumerate(lane_votes):
        for frame in find_peaks(np.pad(votes, 1), height=threshold, distance=spacing)[0] - 1:
            candidates.append((float(votes[frame]), int(frame), lane))
    kept = list(kept)
    extra = []
    # Strongest first, like the distance rule in find_peaks.
    for score, frame, lane in sorted(candidates, key=lambda row: (-row[0], row[1], row[2])):
        if all(
            abs(frame - other) >= spacing
            or distinct_lane_events(signals, frame, lane, other, other_lane)
            for other, other_lane in kept
        ):
            kept.append((frame, lane))
            extra.append((frame, score, lane))
    return sorted(extra)


def proposals(
    ffmpeg,
    video,
    lanes,
    model,
    start,
    end,
    threshold,
    rescue=None,
    *,
    profiles,
    spacing=36,
    stable_camera=False,
    alignment=None,
    on_progress=None,
    occlusion=None,
    on_occlusion=None,
    independent_lanes=False,
    on_recovered=None,
):
    # Decode a context margin on both sides. Suppress competing peaks once on the
    # combined timeline so a dive at a chunk boundary can generate just one clip.
    scores = []
    rescue_scores = []
    coverage = []
    independent_lanes = independent_lanes and len(lanes) > 1
    lane_scores = []
    lane_signals = []
    first = round(start * FPS)
    last = round(end * FPS)
    for i in range(first, last, CHUNK_SECONDS * FPS):
        j = min(i + CHUNK_SECONDS * FPS, last)
        a, b = max(first, i - 3 * FPS), min(last, j + 3 * FPS)
        command = decode_command(ffmpeg, video, a / FPS, (b - a) / FPS)
        scan_lanes = lanes if rescue is None else [*lanes, rescue]
        signals, visibility = crossing_strength(
            command, scan_lanes, stable_camera=stable_camera, alignment=alignment, profiles=profiles,
            occlusion=occlusion,
        )
        gate = signals[: len(lanes)].max(axis=0)
        interior = slice(i - a, j - a)
        bands = audio_bands(command) if model is not None and independent_lanes else None
        x = gate if model is None else audiovisual_features(command, gate, bands)
        if j < last and len(x[interior]) != j - i:
            raise ValueError("Incomplete video or audio in an interior chunk.")
        if len(x[interior]):
            scores.append(
                x[interior] if model is None else probabilities(model, x[interior])
            )
            if independent_lanes:
                n = len(x[interior])
                visual = signals[: len(lanes), interior][:, :n]
                lane_signals.append(visual)
                lane_scores.append(
                    visual if model is None else np.stack([
                        probabilities(model, audiovisual_features(command, row, bands)[interior][:n])
                        for row in signals[: len(lanes)]
                    ])
                )
            if occlusion is not None:
                coverage.append(visibility[interior][: len(x[interior])])
            if rescue is not None:
                rescue_scores.append(signals[-1, interior][: len(x[interior])])
        if on_progress is not None:
            on_progress((j - first) / max(1, last - first))
    if not scores:
        return []
    votes = np.concatenate(scores)
    delay = 0.2 if model is None else 0
    rows = pick_peaks(votes, first, threshold, spacing=spacing, delay=delay)
    rescued = []
    if rescue_scores:
        # A clear descent in the far board's flight path can stand on its own.
        # One second preserves adjacent dives while merging the two signals for a dive.
        times = [t for t, _ in rows]
        for t, _ in pick_peaks(
            np.concatenate(rescue_scores), first, 8, spacing=30, delay=0.2
        ):
            left = bisect_right(times, t - 1)
            if left == len(times) or times[left] >= t + 1:
                rescued.append((t, threshold))
    recovered = {}
    if lane_scores:
        visual = np.concatenate(lane_signals, axis=1)
        kept = [(frame, lane_of(visual, frame)) for frame in (round((t - delay) * FPS) - first for t, _ in rows)]
        kept += [(round((t - 0.2) * FPS) - first, None) for t, _ in rescued]
        for frame, score, lane in independent_lane_peaks(
            np.concatenate(lane_scores, axis=1), visual, kept, threshold, spacing,
        ):
            t = (first + frame) / FPS + delay
            recovered[t] = lane
            rows.append((t, score))
    rows = sorted((t, score) for t, score in rows + rescued if start <= t < end)
    if occlusion is not None:
        visibility = np.concatenate(coverage)
        visible_rows = []
        for t, score in rows:
            evidence = event_score(visibility, round(t * FPS) - first)
            if on_occlusion is not None:
                on_occlusion(t, score, *evidence)
            if not is_obstructed(*evidence):
                visible_rows.append((t, score))
        rows = visible_rows
    if on_recovered is not None:
        for t, score in rows:
            if t in recovered:
                on_recovered(t, score, recovered[t])
    return rows
