"""Recognize a fixed pool view and align it to a crossing preset."""

from concurrent.futures import ThreadPoolExecutor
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
            ffmpeg, "-nostdin", "-v", "error", "-ss", str(time), "-threads", "2", "-i", str(video),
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
    # OpenCV has a much faster vectorized L2 path for floats on Apple Silicon.
    # SIFT stores 128 bytes. Even the largest sum of squared differences
    # (128 * 255**2) is an exactly representable integer in float32.
    matches = cv2.BFMatcher(cv2.NORM_L2).knnMatch(
        scene_descriptors.astype(np.float32, copy=False),
        ref_descriptors.astype(np.float32, copy=False),
        k=2,
    )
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
    try:
        inverse = np.linalg.inv(transform)
    except np.linalg.LinAlgError:
        return None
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
    if len(scenes) < required:
        raise UnknownCamera("Too few frames to confirm the camera view.")
    candidates = {}
    for scene in scenes:
        for key, reference in references.items():
            if key not in geometry:
                continue
            result = align(scene, reference, geometry[key], max_shift, min_visible)
            if result is not None:
                candidates.setdefault(key, []).append(result)
    consistent = []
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


def describe_at(ffmpeg, video, time):
    try:
        return describe(frame_at(ffmpeg, video, time))
    except (ValueError, subprocess.CalledProcessError):
        return None


def survey_times(start, end):
    margin = 0.02 * (end - start)
    count = int(np.clip((end - start) // SURVEY_SPACING, 8, SURVEY_FRAMES))
    return np.linspace(start + margin, end - margin, count).tolist()


def opening_times(start, end):
    # Sample a few seconds apart to avoid selecting a view based on one moving person.
    return [
        start + min(offset, (end - start) * fraction)
        for offset, fraction in ((5, 0.15), (22, 0.45), (44, 0.75))
    ]


def recognize_recording(scene_at, start, end, geometry, references):
    scenes = [scene for time in opening_times(start, end) if (scene := scene_at(time)) is not None]
    try:
        return choose_camera(scenes, references, geometry)
    except UnknownCamera:
        pass
    # The opening often shows the phone being set up. Survey the whole session.
    scenes = [scene for time in survey_times(start, end) if (scene := scene_at(time)) is not None]
    return survey_camera(scenes, references, geometry)


def match_recording(ffmpeg, video, start, end, geometry, archive):
    return recognize_recording(
        lambda time: describe_at(ffmpeg, video, time), start, end, geometry, load_references(archive),
    )


def same_view(first, second, geometry):
    if first is None or second is None:
        return first is second
    camera, matrix = first
    other_camera, other_matrix = second
    if camera != other_camera:
        return False
    matrices = [np.eye(3) if item is None else item for item in (matrix, other_matrix)]
    return line_spread(matrices, geometry[camera]).max() <= 2 * LINE_TOLERANCE


def camera_spans(ffmpeg, video, start, end, geometry, archive, *, backgrounds=False):
    """Return scan intervals and their independently confirmed camera views."""
    references = load_references(archive)
    sampled = {}
    frames = {}

    def sample(time):
        try:
            frame = frame_at(ffmpeg, video, time)
        except (ValueError, subprocess.CalledProcessError):
            return None, None
        return describe(frame), frame

    def remember(time, result):
        sampled[time], frame = result
        if backgrounds and frame is not None:
            frames[time] = frame

    def scene_at(time):
        if time not in sampled:
            remember(time, sample(time))
        return sampled[time]

    # Every survey point is consumed below, even when the opening match
    # succeeds. Bound concurrent seeks and install samples in timestamp order.
    checkpoints = sorted({start, *opening_times(start, end), *survey_times(start, end)})
    with ThreadPoolExecutor(max_workers=2) as pool:
        for time, result in zip(checkpoints, pool.map(sample, checkpoints)):
            remember(time, result)

    try:
        fallback = recognize_recording(scene_at, start, end, geometry, references)
    except UnknownCamera:
        fallback = None

    def align_view(scene, view):
        if scene is None or view is None:
            return None
        camera = view[0]
        if (result := align(scene, references[camera], geometry[camera], REAIMED_SHIFT, REAIMED_VISIBLE_SAMPLES)) is not None:
            return camera, result[1]
        return None

    def confirm(time, scene, preferred):
        # Nearby frames separate a real new pose from an occluder or one false
        # correspondence. Avoid probing neighbouring frames on a stable view.
        if not any(
            camera in geometry and align(
                scene, reference, geometry[camera], REAIMED_SHIFT, REAIMED_VISIBLE_SAMPLES,
            ) is not None
            for camera, reference in references.items()
        ):
            return None
        step = min(1.0, (end - start) / 4)
        if time - step < start:
            neighbours = (time + step, time + 2 * step)
        elif time + step >= end:
            neighbours = (time - 2 * step, time - step)
        else:
            neighbours = (time - step, time + step)
        scenes = [scene, *(scene_at(t) for t in neighbours)]
        if any(item is None for item in scenes):
            return None
        candidates = [{preferred[0]: references[preferred[0]]}, references] if preferred else [references]
        for presets in candidates:
            try:
                return survey_camera(scenes, presets, geometry)
            except UnknownCamera:
                continue
        return None

    def visible_edge(known, unknown, view):
        while abs(known - unknown) > 1:
            probe = (known + unknown) / 2
            if same_view(align_view(scene_at(probe), view), view, geometry):
                known = probe
            else:
                unknown = probe
        return known

    def boundary(left, right, old_view, new_view):
        if old_view is None:
            if same_view(align_view(scene_at(left), new_view), new_view, geometry):
                return left, left
            edge = visible_edge(right, left, new_view)
            return edge, edge
        if new_view is None:
            edge = visible_edge(left, right, old_view)
            return edge, edge
        # Refine the change point, keeping the scan independent of the number
        # of intervening frames. Unknown frames are never used as evidence.
        while right - left > 1:
            mid = (left + right) / 2
            scene = scene_at(mid)
            if same_view(align_view(scene, old_view), old_view, geometry):
                left = mid
            elif same_view(align_view(scene, new_view), new_view, geometry):
                right = mid
            else:
                # Resolve each visible edge independently. Leave the interval
                # between them uncalibrated if the move itself is obscured.
                return visible_edge(left, mid, old_view), visible_edge(right, mid, new_view)
        edge = (left + right) / 2
        return edge, edge

    def background_frame(left, right, view):
        if not backgrounds or view is None:
            return None
        # Use agreement with the span geometry to keep setup and obstruction
        # frames out of the reference. Three nearby measurements are enough.
        center = (left + right) / 2
        candidates = sorted((t for t in frames if left <= t < right), key=lambda t: abs(t - center))
        clear = []
        for time in candidates:
            if same_view(align_view(sampled[time], view), view, geometry):
                clear.append(frames[time])
                if len(clear) == 3:
                    break
        if len(clear) != 3:
            return None
        background = np.median(clear, axis=0).astype(np.uint8)
        matrix = view[1]
        return background if matrix is None else cv2.warpPerspective(background, matrix, (SIZE, SIZE))

    spans = []
    active = None
    span_start = start
    last_seen = start
    for time in checkpoints:
        scene = scene_at(time)
        if same_view(align_view(scene, active), active, geometry) and active is not None:
            last_seen = time
            continue
        found = confirm(time, scene, active or fallback) if scene is not None and scene[1] is not None else None
        if found is None and active is not None and fallback is not None:
            # One missing view can be an obstruction. The frame-level filter
            # decides visibility without assigning a new timeline geometry.
            continue
        if same_view(found, active, geometry):
            last_seen = time
            continue
        old_end, new_start = boundary(last_seen, time, active, found)
        if span_start < old_end:
            spans.append((span_start, old_end, active))
        if old_end < new_start:
            spans.append((old_end, new_start, None))
        span_start, last_seen, active = new_start, time, found
    spans.append((span_start, end, active))
    if not any(view is not None for _, _, view in spans):
        raise UnknownCamera("Could not confidently recognize a view in any interval.")
    return [
        (left, right, view, background_frame(left, right, view))
        for left, right, view in spans
    ]
