"""Recognize a fixed pool view and align it to a crossing preset."""

import subprocess

import cv2
import numpy as np

SIZE = 320
REFERENCE_CORNERS = np.float32([[0, 0], [319, 0], [319, 319], [0, 319]])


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


def align(scene, reference, lanes):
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
    if not cv2.isContourConvex(corners) or displacement.max() > 57:
        return None
    # Ensure the source image still contains nearly all of each crossing line.
    inverse = np.linalg.inv(transform)
    for left, right, upper, lower in lanes:
        x = np.linspace(left, right - 1, 16)
        ends = [(column, y) for y in (upper - 2, lower + 2) for column in x]
        points = project(ends, inverse).reshape(2, 16, 2)
        visible = ((points >= 0) & (points < SIZE)).all(axis=2)
        if (visible.sum(axis=1) < 15).any():
            return None
    return count, transform


class UnknownCamera(ValueError):
    """Too little agreement to place the crossing lines safely."""


def choose_camera(frames, references, geometry):
    candidates = {}
    for frame in frames:
        scene = describe(frame)
        for key, reference in references.items():
            if key not in geometry:
                continue
            result = align(scene, reference, geometry[key])
            if result is not None:
                candidates.setdefault(key, []).append(result)
    consistent = []
    required = min(2, len(frames))
    for key, results in candidates.items():
        corners = np.array([project(REFERENCE_CORNERS, matrix) for _, matrix in results])
        distances = np.linalg.norm(corners[:, None] - corners[None, :], axis=3).max(axis=2)
        votes = np.array([score for score, _ in results])
        agree = distances < 7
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


def load_references(path):
    with np.load(path, allow_pickle=False) as data:
        return {
            entry[:-7]: (data[entry], data[entry[:-7] + ":descriptors"])
            for entry in data.files if entry.endswith(":points")
        }


def match_recording(ffmpeg, video, start, end, geometry, archive):
    # Sample a few seconds apart to avoid selecting a view based on one moving person.
    times = [
        start + min(offset, (end - start) * fraction)
        for offset, fraction in ((5, 0.15), (22, 0.45), (44, 0.75))
    ]
    frames = [frame_at(ffmpeg, video, time) for time in times]
    return choose_camera(frames, load_references(archive), geometry)
