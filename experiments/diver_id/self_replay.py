"""Private, binary 'my clips' benchmark with whole-session validation."""
import argparse
import csv
import json
from pathlib import Path

import cv2
import numpy as np

from track_replay import decode_frames, find_descent, normalized, prepare_crop


def palette_features(frames, path):
    """Describe the visible foreground relative to the stationary background."""
    background = np.median(frames[::3], axis=0).astype(np.uint8)
    background_lab = cv2.cvtColor(background, cv2.COLOR_BGR2LAB)
    neutral = background_lab[(np.abs(background_lab[:, :, 1].astype(float) - 128) < 9)
                             & (np.abs(background_lab[:, :, 2].astype(float) - 128) < 12)
                             & (background_lab[:, :, 0] > 170)]
    white = np.median(neutral, axis=0) if len(neutral) >= 50 else np.array([210, 128, 128])
    patches = []
    specific = []
    palette = []
    for i, x, y, w, h, *_ in path[:-1]:
        crop = frames[i][y:y+h, x:x+w]
        backdrop = background[y:y+h, x:x+w]
        if crop.size < 60:
            continue
        moved = np.max(np.abs(crop.astype(np.int16) - backdrop), axis=2) > 24
        if moved.sum() < 15:
            continue
        lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(float)
        hue = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        samples = lab[moved]
        # Use warm pixels across the moving body, independently of absolute lightness.
        warm = moved & (lab[:, :, 1] > white[1] + 3) & (lab[:, :, 2] > white[2] + 4)
        warm &= (hue[:, :, 0] < 30) | (hue[:, :, 0] > 170)
        skin = lab[warm] if warm.sum() >= 12 else np.empty((0, 3))
        if len(skin):
            fq = np.percentile(skin - white, [15, 50, 85], axis=0).ravel()
        else:
            fq = np.full(9, np.nan)
        specific.append(np.r_[fq, warm.sum() / moved.sum()])
        quantiles = np.percentile(samples - white, [10, 30, 50, 70, 90], axis=0).ravel()
        bins = cv2.calcHist([hue], [0, 1, 2], moved.astype(np.uint8), [9, 3, 4], [0, 180, 0, 256, 0, 256])
        palette.append(np.r_[quantiles, np.sqrt(bins.ravel() / bins.sum())])
        # Suppress the pool and board pixels before embedding.
        patches.append(np.where(moved[:, :, None], crop, np.uint8(114)))
    if not patches:
        return None
    with np.errstate(invalid="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", "All-NaN slice encountered")
            skin = np.nanmedian(specific, axis=0)
    return skin, np.median(palette, axis=0), patches


def motion_features(path, frame_shape):
    height, width = frame_shape[:2]
    values = np.asarray(path)
    speeds = np.diff(values[:, 5:], axis=0) / np.diff(values[:, :1], axis=0)
    boxes = np.c_[values[:, 3] / width, values[:, 4] / height]
    return np.r_[np.quantile(boxes, [.25, .5, .75], axis=0).ravel(), np.median(speeds, axis=0),
                 values[-1, 5:], values[-1, 6] - values[0, 6], len(path)]


def crop_detector(detect, boxes, frame_shape):
    """Magnify the flight corridor so distant diver boxes have more pixels."""
    if not boxes:
        return None
    h, w = frame_shape[:2]
    pad = round(min(h, w) * .14)
    x0 = max(0, min(b[1] for b in boxes) - pad)
    y0 = max(0, min(b[2] for b in boxes) - pad)
    x1 = min(w, max(b[1] + b[3] for b in boxes) + pad)
    y1 = min(h, max(b[2] + b[4] for b in boxes) + pad)

    def locate(frames):
        view = [frame[y0:y1, x0:x1] for frame in frames]
        offset = np.array([x0, y0, x0, y0, 0])
        return [boxes + offset for boxes in detect(view)]

    return locate


def extract(args):
    import torch

    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    model = None
    if args.dino_source and args.dino_weights:
        model = torch.hub.load(args.dino_source, "dinov2_vits14", source="local", pretrained=False)
        model.load_state_dict(torch.load(args.dino_weights, map_location="cpu", weights_only=True))
        model.eval()
    detect = None
    if args.person_weights:
        from ultralytics import YOLO
        net = YOLO(args.person_weights)

        def detect(frames):
            results = net.predict(frames, classes=[0], conf=.16, imgsz=640,
                                  device="mps" if torch.backends.mps.is_available() else "cpu", verbose=False)
            return [r.boxes.data.cpu().numpy()[:, :5] for r in results]

    mean = torch.tensor([.485, .456, .406])[None, :, None, None]
    std = torch.tensor([.229, .224, .225])[None, :, None, None]
    with open(args.frames) as frames_stream, open(args.features, "w") as output:
        for line in frames_stream:
            clip, data = json.loads(line)
            if not data:
                continue
            frames = decode_frames(data)
            if not frames:
                continue
            motion_path = find_descent(frames)
            paths = [("motion", motion_path)]
            if detect is not None:
                locator = crop_detector(detect, motion_path, frames[0].shape) if args.zoom else detect
                if locator is not None:
                    paths.append(("person", find_descent(frames, locator)))
            features = {}
            for name, path in paths:
                if not path:
                    continue
                extracted = palette_features(frames, path)
                if extracted is None:
                    continue
                skin, palette, crops = extracted
                embedding = []
                if model is not None:
                    step = max(1, len(crops) // 5)
                    rgb = np.stack([prepare_crop(crop) for crop in crops[::step][:6]])
                    batch = torch.from_numpy(rgb).permute(0, 3, 1, 2).float().div_(255)
                    with torch.inference_mode():
                        tokens = model.forward_features((batch - mean) / std)["x_norm_clstoken"]
                    embedding = normalized(normalized(tokens.numpy()).mean(axis=0)).tolist()
                features[name] = {
                    "skin": skin.tolist(),
                    "palette": palette.tolist(),
                    "geometry": motion_features(path, frames[0].shape).tolist(),
                    "dino": embedding,
                }
            output.write(json.dumps([clip, features]) + "\n")
            output.flush()


def command_line():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("features", type=Path)
    parser.add_argument("--frames", type=Path, required=True)
    parser.add_argument("--dino-source")
    parser.add_argument("--dino-weights")
    parser.add_argument("--person-weights")
    parser.add_argument("--zoom", action="store_true")
    args = parser.parse_args()
    extract(args)


if __name__ == "__main__":
    command_line()
