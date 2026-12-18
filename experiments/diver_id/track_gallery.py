"""Extract motion-aligned person crops from private, time-aligned review previews."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
import tempfile

import cv2
import numpy as np

from automatic_review import load_rows, atomic_private
from profile_tiles import embed

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'mac-agent'))
from src.personal_clip_features import PersonDetector, find_descent, crop_detector, palette_features


def _preview_frames(ffmpeg: str, preview: Path, offset: float):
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


def track(frames, detect):
    if len(frames) < 30:
        return []
    motion = find_descent(frames)
    full = find_descent(frames, detect)
    zoomed = crop_detector(detect, motion, frames[0].shape)
    zoom = find_descent(frames, zoomed) if zoomed else []
    return max((full, zoom), key=len)


def follow(frames, path):
    """Fill detector gaps and follow a descending track back toward takeoff."""
    if len(path) < 4:
        return []
    gray = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    height, width = gray[0].shape
    boxes = {p[0]: p for p in path}
    for i in range(path[0][0]+1, path[-1][0]):
        if i not in boxes and i-1 in boxes and i+1 in boxes:
            vals = [(a+b)/2 for a, b in zip(boxes[i-1][1:], boxes[i+1][1:])]
            boxes[i] = (i, *map(round, vals[:4]), *vals[4:])
    background = np.median(gray[::3], axis=0).astype(np.uint8)
    for i in range(path[0][0], max(0, path[0][0]-8), -1):
        _, x, y, w, h, *_ = boxes[i]
        mask = np.zeros_like(background)
        mask[y:y+h, x:x+w] = 255
        mask[cv2.absdiff(gray[i], background) < 24] = 0
        points = cv2.goodFeaturesToTrack(gray[i], 48, .01, 2, mask=mask)
        if points is None or len(points) < 4:
            break
        back, ok, _ = cv2.calcOpticalFlowPyrLK(gray[i], gray[i-1], points, None)
        check, valid, _ = cv2.calcOpticalFlowPyrLK(gray[i-1], gray[i], back, None)
        good = (ok & valid).ravel().astype(bool) & (np.linalg.norm(check-points, axis=2).ravel() < 1.5)
        if good.sum() < max(4, .45*len(points)):
            break
        dx, dy = np.rint(np.median((back-points)[good, 0], axis=0)).astype(int)
        x, y = x+int(dx), y+int(dy)
        if (abs(dx) > .06*width or not -.17*height <= dy <= .04*height
                or x < 0 or y < 0 or x+w > width or y+h > height or abs(dx)+abs(dy) < 2):
            break
        boxes[i-1] = (i-1, x, y, w, h, (x+w/2)/width, (y+h/2)/height)
    return [boxes[i] for i in sorted(boxes)]


def crops(frames, path):
    background = np.median(frames[::3], axis=0).astype(np.uint8)
    images = []
    for i in np.linspace(0, len(path)-1, 6).round().astype(int):
        frame, x, y, w, h, *_ = path[i]
        region = np.s_[y:y+h, x:x+w]
        pixels = frames[frame][region]
        changed = cv2.absdiff(pixels, background[region]).max(axis=2) > 24
        side = max(w, h)
        canvas = np.full((side, side, 3), 114, dtype=np.uint8)
        top, left = (side-h)//2, (side-w)//2
        canvas[top:top+h, left:left+w] = np.where(changed[..., None], pixels[:, :, ::-1], 114)
        images.append(cv2.resize(canvas, (140, 140)))
    return np.stack(images)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rows', required=True, type=Path)
    parser.add_argument('--clips', required=True, type=Path)
    parser.add_argument('--weights', required=True, type=Path)
    parser.add_argument('--follow', action='store_true')
    parser.add_argument('--coreml', action='store_true')
    parser.add_argument('--dino', nargs=2, type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--archive', type=Path, help='Private paired benchmark descriptors')
    args = parser.parse_args()
    if args.archive and not args.dino:
        parser.error('--archive requires --dino')
    cv2.setNumThreads(3)
    detect = PersonDetector(args.weights, coreml=args.coreml)
    encoder = embed(*args.dino) if args.dino else None
    results = []
    vectors = {}
    count = 0
    start = time.monotonic()
    for c in load_rows(args.rows):
        # The file name binds the exact review window, as in clip_previews.py.
        a, b = [round(c.version[key] * 1000) for key in ('start_s', 'end_s')]
        source = next((p for v in (3, 2) if
                       (p := args.clips / f'{c.id}-{a}-{b}-v{v}.mp4').is_file()), None)
        if not source or c.skipped or not c.version['etag']:
            continue
        count += 1
        frames = _preview_frames('ffmpeg', source, c.version['detection_s'] - c.version['start_s'] - 3)
        path = track(frames, detect)
        if args.follow:
            path = follow(frames, path)
        descriptor = palette_features(frames, path) if path else None
        if descriptor is None:
            continue
        features = [float(f) if np.isfinite(f) else None for f in descriptor]
        result = dict(id=c.id, video=c.video, candidate=json.dumps(c.version), features=json.dumps(features))
        if encoder:
            result['embedding'] = encoder(crops(frames, path))[0].tolist()
            vectors[str(c.id)] = np.r_[descriptor[10:], result['embedding']]
        results.append(result)
    atomic_private(args.output, results)
    if args.archive:
        with tempfile.NamedTemporaryFile(dir=args.archive.parent, delete=False) as staged:
            np.savez_compressed(staged, **vectors)
        Path(staged.name).replace(args.archive)
    print(f'{len(results)} tracks from {count} previews in {time.monotonic()-start:.1f} seconds')


if __name__ == '__main__':
    main()
