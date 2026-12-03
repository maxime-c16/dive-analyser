"""Recognize a fixed pool view and align it to a crossing preset."""

import subprocess

import cv2
import numpy as np

SIZE = 320
REFERENCE_CORNERS = np.float32([[0, 0], [319, 0], [319, 319], [0, 319]])
# Largest corner shift and fewest visible samples (of 16) per crossing line for
# a preset view. A tripod phone turned on its mount stays a homography of the
# preset, so the survey also accepts a re-aimed view that crops the end of a
# line; the cropped slice reads no motion.
MAX_SHIFT = 57
VISIBLE_SAMPLES = 15
REAIMED_SHIFT = 96
REAIMED_VISIBLE_SAMPLES = 12
# Survey: frames spread across the recording when the opening samples fail
# (setup footage, people in front of the phone), and the agreement, in pixels at
# the crossing lines, that the frames must share to count as one camera position.
SURVEY_FRAMES = 24
SURVEY_SPACING = 120
LINE_TOLERANCE = 4


def frame_at(ffmpeg, video, time):
    raw = subprocess.check_output(
        [
            ffmpeg, "-nostdin", "-v", "error", "-ss", str(time), "-i", str(video),
            "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={SIZE}:{SIZE}",
            "-pix_fmt", "gray", "-f", "rawvideo", "-",
        ]
    )
    if len(raw) != SIZE * SIZE:
        raise ValueError(f"No reference frame at {time:g} seconds.")
    return np.frombuffer(raw, np.uint8).reshape((SIZE, SIZE))


def describe(frame):
    # Look above the busiest part of the water for the permanent pool structure.
    mask = np.full(frame.shape, 255, np.uint8)
    mask[240:] = 0
    sift = cv2.SIFT_create(
        nfeatures=750,
        nOctaveLayers=3,
        contrastThreshold=0.025,
        edgeThreshold=10,
        sigma=1.6,
        descriptorType=cv2.CV_8U,
    )
    points, descriptors = sift.detectAndCompute(frame, mask)
    return np.float32([p.pt for p in points]).reshape(-1, 2), descriptors


def project(points, transform):
    return cv2.perspectiveTransform(np.float32(points)[None, :, :], transform)[0]


def align(scene, reference, lanes, max_shift=MAX_SHIFT, min_visible=VISIBLE_SAMPLES):
    scene_points, scene_descriptors = scene
    ref_points, ref_descriptors = reference
    if scene_descriptors is None or len(ref_descriptors) < 2:
        return None
    matches = cv2.BFMatcher(cv2.NORM_L2).knnMatch(scene_descriptors, ref_descriptors, k=2)
    unique = {}
    for best, second in matches:
        if best.distance < 0.75 * second.distance:
            previous = unique.get(best.trainIdx)
            if previous is None or best.distance < previous.distance:
                unique[best.trainIdx] = best
    if len(unique) < 24:
        return None
    source = scene_points[[m.queryIdx for m in unique.values()]]
    target = ref_points[[m.trainIdx for m in unique.values()]]
    transform, accepted = cv2.findHomography(source, target, cv2.RANSAC, 2.5)
    if transform is None or not np.isfinite(transform).all():
        return None
    inliers = accepted.ravel().astype(bool)
    count = int(inliers.sum())
    if (
        count < max(24, 0.45 * len(inliers))
        or cv2.contourArea(cv2.convexHull(target[inliers])) < 4500
    ):
        return None
    corners = project(REFERENCE_CORNERS, transform)
    displacement = np.linalg.norm(corners - REFERENCE_CORNERS, axis=1)
    if not cv2.isContourConvex(corners) or displacement.max() > max_shift:
        return None
    # Ensure the source image still contains nearly all of each crossing line.
    inverse = np.linalg.inv(transform)
    for left, right, upper, lower in lanes:
        x = np.linspace(left, right - 1, 16)
        ends = [(column, y) for y in (upper - 2, lower + 2) for column in x]
        points = project(ends, inverse).reshape(2, 16, 2)
        visible = ((points >= 0) & (points < SIZE)).all(axis=2)
        if (visible.sum(axis=1) < min_visible).any():
            return None
    return count, transform


class UnknownCamera(ValueError):
    """Too little agreement to place the crossing lines safely."""


def line_points(lanes):
    return np.float32(
        [(x, y) for left, right, upper, lower in lanes for x in (left, right - 1) for y in (upper, lower)]
    )


def corner_spread(matrices, lanes):
    corners = np.array([project(REFERENCE_CORNERS, matrix) for matrix in matrices])
    return np.linalg.norm(corners[:, None] - corners[None, :], axis=3).max(axis=2)


def line_spread(matrices, lanes):
    # Where each frame would read the crossing lines, in source pixels. The
    # image corners extrapolate far beyond the matched structure and jitter
    # more than the lines themselves.
    points = line_points(lanes)
    lines = np.array([project(points, np.linalg.inv(matrix)) for matrix in matrices])
    return np.linalg.norm(lines[:, None] - lines[None, :], axis=3).max(axis=2)


def choose_camera(
    scenes, references, geometry, *, max_shift=MAX_SHIFT, min_visible=VISIBLE_SAMPLES,
    spread=corner_spread, tolerance=7, required=2,
):
    candidates = {}
    for scene in scenes:
        for key, reference in references.items():
            if key not in geometry:
                continue
            result = align(scene, reference, geometry[key], max_shift, min_visible)
            if result is not None:
                candidates.setdefault(key, []).append(result)
    consistent = []
    required = min(required, len(scenes))
    for key, results in candidates.items():
        distances = spread([matrix for _, matrix in results], geometry[key])
        votes = np.array([score for score, _ in results])
        agree = distances < tolerance
        support = np.where(agree.sum(axis=1) >= required, agree @ votes, 0)
        if support.max():
            best = max(range(len(results)), key=lambda index: (support[index], votes[index]))
            consistent.append((support[best], key, results[best][1]))
    consistent.sort(key=lambda result: result[0], reverse=True)
    if not consistent or (len(consistent) > 1 and consistent[0][0] < 1.2 * consistent[1][0]):
        raise UnknownCamera("Could not confidently recognize the camera view.")
    _, key, transform = consistent[0]
    if np.linalg.norm(project(REFERENCE_CORNERS, transform) - REFERENCE_CORNERS, axis=1).max() < 1.5:
        transform = None
    return key, transform


def survey_camera(scenes, references, geometry):
    """Recognize the view from frames spread across the whole recording."""
    for max_shift, min_visible in ((MAX_SHIFT, VISIBLE_SAMPLES), (REAIMED_SHIFT, REAIMED_VISIBLE_SAMPLES)):
        try:
            return choose_camera(
                scenes, references, geometry, max_shift=max_shift, min_visible=min_visible,
                spread=line_spread, tolerance=LINE_TOLERANCE, required=3,
            )
        except UnknownCamera:
            continue
    raise UnknownCamera("Could not confidently recognize the camera view.")


def load_references(path):
    with np.load(path, allow_pickle=False) as data:
        return {
            entry[:-7]: (data[entry], data[entry[:-7] + ":descriptors"])
            for entry in data.files if entry.endswith(":points")
        }


def survey_times(start, end):
    margin = 0.02 * (end - start)
    count = int(np.clip((end - start) // SURVEY_SPACING, 8, SURVEY_FRAMES))
    return np.linspace(start + margin, end - margin, count).tolist()


def match_recording(ffmpeg, video, start, end, geometry, archive):
    references = load_references(archive)
    # Sample a few seconds apart to avoid selecting a view based on one moving person.
    times = [
        start + min(offset, (end - start) * fraction)
        for offset, fraction in ((5, 0.15), (22, 0.45), (44, 0.75))
    ]
    scenes = [describe(frame_at(ffmpeg, video, time)) for time in times]
    try:
        return choose_camera(scenes, references, geometry)
    except UnknownCamera:
        pass
    # The opening often shows the phone being set up. Survey the whole session.
    scenes = []
    for time in survey_times(start, end):
        try:
            scenes.append(describe(frame_at(ffmpeg, video, time)))
        except (ValueError, subprocess.CalledProcessError):
            continue
    return survey_camera(scenes, references, geometry)
