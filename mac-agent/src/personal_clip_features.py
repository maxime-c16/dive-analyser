"""Foreground color features for the opt-in personal triage model."""

import cv2
import numpy as np

CROSSING_FRAME = 30
PALETTE_SIZE = 133


def find_descent(frames, detect=None):
    """Select a moving path with consistent horizontal position and downward speed."""
    if len(frames) < CROSSING_FRAME:
        return []
    height, width = frames[0].shape[:2]
    gray = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames])
    background = np.median(gray, axis=0).astype(np.uint8)
    kernel = np.ones((3, 3), np.uint8)
    layers = {}
    endpoints = []
    first = CROSSING_FRAME - 15
    end = min(len(frames), CROSSING_FRAME + 1)
    detections = detect(frames[first:end]) if detect is not None else None
    for i in range(first, end):
        mask = (cv2.absdiff(gray[i], background) > 24).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        if detections is None:
            _, _, boxes, centers = cv2.connectedComponentsWithStats(mask)
            candidates = [(box, center, 0) for box, center in zip(boxes[1:], centers[1:])]
        else:
            candidates = []
            for x1, y1, x2, y2, confidence in detections[i-first]:
                x1, y1, x2, y2 = map(int, (x1, y1, x2, y2))
                w, h = x2-x1, y2-y1
                if w <= 0 or h <= 0 or np.mean(mask[y1:y2, x1:x2]) < .08:
                    continue
                candidates.append(((x1, y1, w, h, w*h), np.array([x1+w/2, y1+h/2]), confidence))
        states = []
        # Constrain the candidate set without preferring the largest moving person.
        for box, center, confidence in sorted(candidates, key=lambda r: -r[0][4])[:20]:
            left, top, w, h, area = box
            x, y = center / [width, height]
            max_area = .06 if detections is not None else .025
            if not (20 <= area < max_area * height * width and .15 < y < .93):
                continue
            best, path = 1.0 + confidence, []
            for j in (i - 1, i - 2):
                gap = i - j
                for score, prev_x, prev_y, prev_path in layers.get(j, []):
                    dx, dy = abs(x - prev_x) / gap, (y - prev_y) / gap
                    if dx < .06 and .006 < dy < .17:
                        reward = score + 1.15 + confidence - 8 * dx - .2 * (gap - 1)
                        if reward > best:
                            best, path = reward, prev_path
            path = [*path, (i, int(left), int(top), int(w), int(h), float(x), float(y))]
            states.append((best, x, y, path))
            if i >= CROSSING_FRAME - 7 and len(path) >= 4 and y - path[0][-1] >= .09:
                endpoints.append((best + .12 * (i - CROSSING_FRAME), path))
        layers[i] = states
    return max(endpoints, key=lambda a: a[0])[1] if endpoints else []


def palette_features(frames, path):
    """Describe the visible foreground relative to the stationary background."""
    background = np.median(frames[::3], axis=0).astype(np.uint8)
    background_lab = cv2.cvtColor(background, cv2.COLOR_BGR2LAB)
    neutral = background_lab[(np.abs(background_lab[:, :, 1].astype(float) - 128) < 9)
                             & (np.abs(background_lab[:, :, 2].astype(float) - 128) < 12)
                             & (background_lab[:, :, 0] > 170)]
    white = np.median(neutral, axis=0) if len(neutral) >= 50 else np.array([210, 128, 128])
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
    if not palette:
        return None
    with np.errstate(invalid="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", "All-NaN slice encountered")
            skin = np.nanmedian(specific, axis=0)
    return np.r_[skin, np.median(palette, axis=0)]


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

class PersonDetector:
    """COCO YOLO11 ONNX, reading only the person class."""

    def __init__(self, path, *, coreml=False):
        self.input_name = None
        if coreml:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 3
            options.inter_op_num_threads = 1
            self.model = ort.InferenceSession(str(path), sess_options=options,
                                              providers=["CoreMLExecutionProvider", "CPUExecutionProvider"])
            if "CoreMLExecutionProvider" not in self.model.get_providers():
                raise RuntimeError("Core ML execution is unavailable")
            self.input_name = self.model.get_inputs()[0].name
        else:
            self.model = cv2.dnn.readNetFromONNX(str(path))

    def predict(self, blob):
        if self.input_name is not None:
            return self.model.run(None, {self.input_name: blob})[0]
        self.model.setInput(blob)
        return self.model.forward()

    def __call__(self, frames):
        results = []
        for frame in frames:
            h, w = frame.shape[:2]
            scale = min(640 / h, 640 / w)
            w_scaled, h_scaled = round(w * scale), round(h * scale)
            left, top = (640 - w_scaled) // 2, (640 - h_scaled) // 2
            image = np.full((640, 640, 3), 114, dtype=np.uint8)
            image[top:top+h_scaled, left:left+w_scaled] = cv2.resize(frame, (w_scaled, h_scaled))
            blob = cv2.dnn.blobFromImage(image, 1 / 255, (640, 640), swapRB=True)
            predictions = self.predict(blob)[0].T
            person = predictions[predictions[:, 4] >= .16, :5]
            if not len(person):
                results.append(np.empty((0, 5)))
                continue
            boxes = person[:, :4].copy()
            boxes[:, :2] -= boxes[:, 2:4] * .5 + [left, top]
            boxes /= scale
            indices = cv2.dnn.NMSBoxes(boxes.tolist(), person[:, 4].tolist(), .16, .7)
            indices = np.asarray(indices, dtype=int).ravel()
            visible = boxes[indices].copy()
            visible[:, 2:4] += visible[:, :2]
            visible[:, (0, 2)] = np.clip(visible[:, (0, 2)], 0, w)
            visible[:, (1, 3)] = np.clip(visible[:, (1, 3)], 0, h)
            results.append(np.c_[visible, person[indices, 4]])
        return results


def describe(frames, detect):
    if len(frames) < CROSSING_FRAME:
        return None
    motion = find_descent(frames)
    full = find_descent(frames, detect)
    zoomed = crop_detector(detect, motion, frames[0].shape)
    zoom_path = find_descent(frames, zoomed) if zoomed else []
    path = zoom_path if len(zoom_path) > len(full) else full
    return palette_features(frames, path) if path else None
