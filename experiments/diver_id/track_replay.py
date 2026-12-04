"""Flight-track and few-shot recognition experiments over the private DiverID replay.

Input frames are an MJPEG sequence at 10 fps from 3 seconds before the detector
timestamp through 0.4 seconds after, retaining the video's aspect ratio.
"""
import argparse
import base64
from collections import defaultdict
import json
from itertools import combinations
from pathlib import Path

import cv2
import numpy as np

from replay import load_clips, rank_temporal, report

FPS = 10
CROSSING_FRAME = 3 * FPS


def decode_frames(data):
    frames = []
    for chunk in base64.b64decode(data).split(b"\xff\xd9"):
        if chunk:
            frame = cv2.imdecode(np.frombuffer(chunk + b"\xff\xd9", np.uint8), 1)
            if frame is not None:
                frames.append(frame)
    return frames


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


def crops_for_path(frames, path):
    crops = []
    # Exclude the last sample, which is the most likely to contain splash.
    step = max(1, (len(path) - 1) // 5)
    for i, x, y, w, h, *_ in path[:-1:step][:6]:
        frame = frames[i]
        margin_x, margin_y = max(4, round(w * .25)), max(4, round(h * .25))
        patch = frame[max(0, y-margin_y):y+h+margin_y, max(0, x-margin_x):x+w+margin_x]
        if patch.size:
            crops.append(patch)
    return crops


def normalized(values):
    return values / np.maximum(np.linalg.norm(values, axis=-1, keepdims=True), 1e-8)


def prepare_crop(crop):
    h, w = crop.shape[:2]
    side = max(h, w)
    canvas = np.full((side, side, 3), 114, dtype=np.uint8)
    y, x = (side - h) // 2, (side - w) // 2
    canvas[y:y+h, x:x+w] = crop
    return cv2.resize(canvas[:, :, ::-1], (140, 140), interpolation=cv2.INTER_LINEAR)


def extract(frame_file, dino_src, dino_weights, output, montage=None, person_weights=None):
    import torch

    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    model = torch.hub.load(dino_src, "dinov2_vits14", source="local", pretrained=False)
    model.load_state_dict(torch.load(dino_weights, map_location="cpu", weights_only=True))
    model.eval()
    detect = None
    if person_weights:
        from ultralytics import YOLO

        person_model = YOLO(person_weights)

        def detect(frames):
            results = person_model.predict(frames, classes=[0], conf=.16, imgsz=640,
                                           device="mps" if torch.backends.mps.is_available() else "cpu",
                                           verbose=False)
            return [r.boxes.data.cpu().numpy()[:, :5] for r in results]

    payload = {}
    previews = []
    with open(frame_file) as stream:
        for line in stream:
            clip, data = json.loads(line)
            if not data:
                continue
            frames = decode_frames(data)
            path = find_descent(frames, detect)
            crops = crops_for_path(frames, path)
            if not crops:
                continue
            rgb = torch.from_numpy(np.stack([prepare_crop(c) for c in crops]))
            rgb = rgb.permute(0, 3, 1, 2).float().div_(255)
            mean = torch.tensor([.485, .456, .406])[None, :, None, None]
            std = torch.tensor([.229, .224, .225])[None, :, None, None]
            with torch.inference_mode():
                outputs = model.forward_features((rgb - mean) / std)
            payload[f"dino_{clip}"] = normalized(outputs["x_norm_clstoken"].numpy())
            hsv_hists = []
            for crop in crops:
                hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
                hist = cv2.calcHist([hsv], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256])
                hsv_hists.append(np.sqrt(hist.ravel() / hist.sum()))
            payload[f"color_{clip}"] = np.asarray(hsv_hists)
            if montage and len(previews) < 12:
                index, x, y, w, h, *_ = path[len(path)//2]
                frame = frames[index].copy()
                cv2.rectangle(frame, (x, y), (x+w, y+h), (30, 240, 240), 3)
                card = cv2.resize(frame, (280, 170))
                cv2.putText(card, str(clip), (8, 24), cv2.FONT_HERSHEY_SIMPLEX, .7, (255,255,255), 2)
                previews.append(card)
    np.savez_compressed(output, **payload)
    if montage and previews:
        while len(previews) % 3:
            previews.append(np.zeros_like(previews[0]))
        cv2.imwrite(str(montage), np.vstack([np.hstack(previews[i:i+3]) for i in range(0, len(previews), 3)]))
    print(f"Extracted tracked features for {len(payload) // 2} clips")


def prototypes(gallery, means, target):
    scores = defaultdict(list)
    for row in gallery:
        scores[row["diver"]].append(float(means[row["id"]] @ means[target]))
    return sorted(scores, key=lambda diver: -np.mean(sorted(scores[diver], reverse=True)[:2]))


def frame_matches(gallery, arrays, target):
    scores = defaultdict(list)
    for row in gallery:
        similarity = arrays[target] @ arrays[row["id"]].T
        scores[row["diver"]].append(float((similarity.max(axis=0).mean() + similarity.max(axis=1).mean()) / 2))
    return sorted(scores, key=lambda diver: -np.mean(sorted(scores[diver], reverse=True)[:2]))


def fitted_classifier(gallery, means, target):
    from sklearn.linear_model import LogisticRegression

    labels = [r["diver"] for r in gallery]
    if len(set(labels)) < 2:
        return list(dict.fromkeys(labels))
    training = np.stack([means[r["id"]] for r in gallery])
    model = LogisticRegression(C=8, class_weight="balanced").fit(training, labels)
    positions = np.argsort(-model.predict_proba(means[target][None])[0])
    return model.classes_[positions].tolist()


def rerank(rotation, appearance, weight):
    if not rotation or not appearance:
        return rotation or appearance
    visual_rank = {d: i for i, d in enumerate(appearance)}
    original_rank = {d: i for i, d in enumerate(rotation)}
    return sorted(rotation, key=lambda d: -(1 / (2 + original_rank[d])
                                          + weight / (2 + visual_rank.get(d, len(appearance)))))


def pair_features(a, b, means, colors):
    delta = np.abs(means[a] - means[b])
    color_similarity = colors[a] @ colors[b]
    return np.r_[delta, means[a] @ means[b], color_similarity]


def train_pair_models(sampled, means, colors, earlier_only=False):
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline

    recordings = defaultdict(list)
    for row in sampled:
        recordings[row["video"]].append(row)
    samples = []
    for group in recordings.values():
        for a, b in combinations(group, 2):
            features = pair_features(a["id"], b["id"], means, colors)
            samples.append((a["key"], features, a["diver"] == b["diver"]))
    dates = {}
    for row in sampled:
        if row["recorded_at"]:
            date = row["recorded_at"][:10]
            dates[row["key"]] = min(date, dates.get(row["key"], date))
    models = {}
    for key in {row["key"] for row in sampled}:
        training = [
            (x, y) for session, x, y in samples
            if session != key and (
                not earlier_only or (session in dates and key in dates and dates[session] < dates[key])
            )
        ]
        if len({y for _, y in training}) != 2:
            continue
        x, y = zip(*training)
        models[key] = make_pipeline(
            StandardScaler(), LogisticRegression(C=.05, class_weight="balanced", max_iter=500),
        ).fit(np.stack(x), y)
    return models


def pair_ranking(model, gallery, means, colors, clip):
    if model is None or not gallery:
        return []
    x = np.stack([pair_features(r["id"], clip, means, colors) for r in gallery])
    probabilities = model.predict_proba(x)[:, 1]
    scores = defaultdict(list)
    for row, score in zip(gallery, probabilities):
        scores[row["diver"]].append(score)
    return sorted(scores, key=lambda diver: -np.mean(sorted(scores[diver], reverse=True)[:2]))


def score_duplicate_suggestions(sampled, means, colors):
    """Test whether two mutually nearest clips are worth reviewing together."""
    recordings = defaultdict(list)
    for row in sampled:
        recordings[row["video"]].append(row)
    for label, embeddings in (("DINOv2", means), ("color", colors)):
        suggestions = []
        covered = set()
        for group in recordings.values():
            nearest = {}
            rows = {r["id"]: r for r in group}
            for a in group:
                eligible = [b for b in group if abs(a["t"] - b["t"]) >= 2]
                if eligible:
                    nearest[a["id"]] = max(eligible, key=lambda b: embeddings[a["id"]] @ embeddings[b["id"]])["id"]
            for a, b in nearest.items():
                if a < b and nearest.get(b) == a:
                    suggestions.append(rows[a]["diver"] == rows[b]["diver"])
                    covered.update((a, b))
        print(f"Same recording / mutual nearest {label}: "
              f"{sum(suggestions)}/{len(suggestions)} correct pairs, "
              f"{len(covered)}/{len(sampled)} clips covered")


def load_features(path):
    with np.load(path) as raw:
        arrays = {int(k.split("_")[1]): raw[k] for k in raw if k.startswith("dino_")}
        colors = {int(k.split("_")[1]): raw[k] for k in raw if k.startswith("color_")}
    return arrays, colors


def cohort_rankings(rotation, visual, recents):
    return {
        "Full cohort / rotation": rotation,
        "Full cohort / rotation then visual": list(dict.fromkeys(rotation + visual)),
        "Full cohort / rotation & replayed recents": list(dict.fromkeys(rotation + recents)),
        "Full cohort / rotation, visual & recents": list(dict.fromkeys(rotation + visual + recents)),
    }


def log_rankings(results, truth, entries):
    for name, ranking in entries.items():
        rank = ranking.index(truth) if truth in ranking else (-1 if ranking else None)
        results[name].append(rank)


def evaluate(clip_file, features_file, queries_file=None, cohort=None):
    clips = load_clips(clip_file)
    arrays, colors = load_features(features_file)
    gallery_ids = set(arrays)
    query_ids = gallery_ids
    if queries_file is not None:
        query_arrays, query_colors = load_features(queries_file)
        if gallery_ids & query_arrays.keys():
            raise ValueError("Gallery and held-out queries must be disjoint")
        query_ids = set(query_arrays)
        arrays.update(query_arrays)
        colors.update(query_colors)
    means = {clip: normalized(value.mean(axis=0)) for clip, value in arrays.items()}
    ranked = defaultdict(list)
    sampled = [r for r in clips if r["id"] in gallery_ids]
    mean_colors = {clip: normalized(value.mean(axis=0)) for clip, value in colors.items()}
    models = train_pair_models(sampled, means, mean_colors)
    prospective = train_pair_models(sampled, means, mean_colors, earlier_only=True)
    evaluated = [r for r in clips if r["id"] in (cohort or query_ids)]
    for q in evaluated:
        clip, truth = q["id"], q["diver"]
        prior = [r for r in clips if r["key"] == q["key"] and 2 <= q["t"]-r["t"] <= 900]
        gallery = [r for r in prior if r["id"] in gallery_ids and r["video"] == q["video"]]
        rotation = rank_temporal(prior, q)
        confirmed = sorted(
            (r for r in clips if 2 <= q["t"] - r["t"] and r["recorded_at"]),
            key=lambda r: r["t"], reverse=True,
        )
        recents = list(dict.fromkeys(r["diver"] for r in confirmed))[:12]
        earlier_recents = list(dict.fromkeys(
            r["diver"] for r in confirmed
            if r["key"] != q["key"] and r["recorded_at"][:10] < q["recorded_at"][:10]
        ))[:12]
        cold_start = {"Cold start / recents from previous days": earlier_recents}
        if clip not in query_ids:
            cold_start["Cold start / visuals then recents"] = earlier_recents
            log_rankings(ranked, truth, cohort_rankings(rotation, [], recents) | cold_start)
            continue
        appearance = prototypes(gallery, means, clip)
        pair_model = models.get(q["key"])
        entries = {
            "Tracked / rotation": rotation,
            "Tracked / colors matched by frame": frame_matches(gallery, colors, clip),
            "Tracked / DINOv2 clip prototypes": appearance,
            "Tracked / DINOv2 frame matching": frame_matches(gallery, arrays, clip),
            "Tracked / DINOv2 fitted classifier": fitted_classifier(gallery, means, clip),
            "Tracked / metric trained on other sessions": pair_ranking(
                pair_model, gallery, means, mean_colors, clip),

            "Tracked / rotation + DINOv2 (weight .25)": rerank(rotation, appearance, .25),
            "Tracked / rotation + DINOv2 (weight .5)": rerank(rotation, appearance, .5),
        }
        one_shot = {}
        for ref in sorted(gallery, key=lambda r: r["t"]):
            one_shot.setdefault(ref["diver"], ref)
        if truth in one_shot:
            entries["One reference / DINOv2"] = prototypes(one_shot.values(), means, clip)
            entries["One reference / rotation (matched)"] = rotation
        older = [r for r in sampled if r["key"] != q["key"] and r["linked"] == "t"
                 and r["recorded_at"] and q["recorded_at"]
                 and r["recorded_at"][:10] < q["recorded_at"][:10]]
        classifier = fitted_classifier(older, means, clip)
        cold_start["Cold start / visuals then recents"] = list(dict.fromkeys(classifier + earlier_recents))
        entries.update(cohort_rankings(rotation, classifier, recents) | cold_start)
        if q["linked"] == "t" and any(r["diver"] == truth for r in older):
            entries["Cross-session / DINOv2 prototypes"] = prototypes(older, means, clip)
            entries["Cross-session / DINOv2 classifier"] = classifier
            entries["Cross-session / rotation (matched)"] = rotation
            entries["Cross-session / rotation then visual"] = list(dict.fromkeys(rotation + classifier))
            entries["Cross-session / earlier-only learned metric"] = pair_ranking(
                prospective.get(q["key"]), older, means, mean_colors, clip,
            )
            if truth not in {r["diver"] for r in prior}:
                entries["Cross-session / truth absent from rotation"] = classifier
            entries["Cross-session / learned metric"] = pair_ranking(pair_model, older, means, mean_colors, clip)
            entries["Cross-session / frequency"] = sorted({r["diver"] for r in older},
                key=lambda diver: -sum(r["diver"] == diver for r in older))
        log_rankings(ranked, truth, entries)
    report(ranked)
    score_duplicate_suggestions(sampled, means, mean_colors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clips", type=Path)
    parser.add_argument("features", type=Path)
    parser.add_argument("--frames", type=Path)
    parser.add_argument("--dino-source")
    parser.add_argument("--weights")
    parser.add_argument("--montage", type=Path)
    parser.add_argument("--person-weights")
    parser.add_argument("--queries", type=Path)
    parser.add_argument("--cohort", type=Path)
    args = parser.parse_args()
    if args.frames:
        if not (args.dino_source and args.weights):
            parser.error("--frames requires --dino-source and --weights")
        extract(args.frames, args.dino_source, args.weights, args.features, args.montage, args.person_weights)
    cohort = {int(line) for line in args.cohort.read_text().splitlines()} if args.cohort else None
    evaluate(args.clips, args.features, args.queries, cohort)


if __name__ == "__main__":
    main()
