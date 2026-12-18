"""Offline DiverID replay over private CSV labels and optional extracted JPEG frames.

Usage: python replay.py clips.csv [frames.jsonl]
CSV fields: id, video, session, recorded_at, t, diver, linked, triage_status,
assignment_parent_id, sync_partner_id. JSONL rows are [id, base64 MJPEG].
The temporal replay uses confirmed clips in recording order as feedback.
"""
import argparse
import base64
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import json
from statistics import median


def load_clips(path):
    rows = []
    with open(path, newline="") as stream:
        for row in csv.DictReader(stream):
            if (row["triage_status"] != "kept" or not row["diver"]
                or row["assignment_parent_id"] or row["sync_partner_id"]):
                continue
            row["id"], row["diver"] = int(row["id"]), int(row["diver"])
            row["local_t"] = float(row["t"])
            if row["recorded_at"] and int(row["session"]):
                row["key"] = f"s{row['session']}"
                start = datetime.fromisoformat(row["recorded_at"])
                epoch = datetime(1970, 1, 1, tzinfo=timezone.utc if start.tzinfo else None)
                offset = start - epoch
                row["t"] = round(offset.total_seconds() + row["local_t"], 2)
            else:
                row["key"], row["t"] = f"v{row['video']}", row["local_t"]
            rows.append(row)
    overlaps = Counter((row["video"], row["local_t"]) for row in rows)
    return [row for row in rows if overlaps[row["video"], row["local_t"]] == 1]


def rank_temporal(pool, target):
    t = target["t"]
    local = [r for r in pool if r["key"] == target["key"] and abs(t - r["t"]) <= 900]
    visits = defaultdict(set)
    for row in sorted(local, key=lambda r: -r["id"]):
        visits[row["diver"]].add(row["t"])
    visits = {diver: sorted(times) for diver, times in visits.items()}
    gaps = [b-a for times in visits.values() for a, b in zip(times, times[1:])]
    period = median(gaps) if len(gaps) >= 3 else None
    rotation = {}
    for diver, times in visits.items():
        before = max((x for x in times if x <= t), default=float("-inf"))
        gap = min(abs(t-x) for x in times)
        if period is not None and gap > 1.2 * period:
            gap = 2.4 * period - gap
        rotation[diver] = (-gap, before)
    return sorted(rotation, key=rotation.get)


def rank_transition(pool, target, rotation):
    local = [r for r in pool if r["key"] == target["key"] and 0 < target["t"]-r["t"] <= 900]
    if not local:
        return []
    last = local[-1]["diver"]
    transitions = Counter(b["diver"] for a,b in zip(local, local[1:]) if a["diver"] == last)
    return sorted(rotation, key=lambda diver: -transitions[diver])


def histogram(frame, mask=None):
    import cv2
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], mask, [12, 4, 4], [0, 180, 0, 256, 0, 256])
    return (hist / max(1, hist.sum())).ravel()


def create_encoder():
    import torch
    from torchvision.models import MobileNet_V3_Small_Weights, mobilenet_v3_small

    torch.set_num_threads(2)
    weights = MobileNet_V3_Small_Weights.DEFAULT
    model = mobilenet_v3_small(weights=weights).eval()
    preprocess = weights.transforms()

    def encode(crops):
        import numpy as np
        batch = torch.from_numpy(np.stack(crops)).permute(0, 3, 1, 2).contiguous()
        with torch.inference_mode():
            maps = model.features(preprocess(batch))
            pooled = model.avgpool(maps).flatten(1)
            mean = torch.nn.functional.normalize(pooled, dim=1).mean(dim=0)
            return torch.nn.functional.normalize(mean, dim=0).numpy()

    return encode


def visual_features(jpeg, encode=None):
    import cv2
    import numpy as np
    images = [cv2.imdecode(np.frombuffer(chunk + b"\xff\xd9", np.uint8), 1)
              for chunk in jpeg.split(b"\xff\xd9") if chunk]
    images = [image for image in images if image is not None]
    if len(images) < 8:
        return None
    frames = np.stack(images)
    background = np.median(frames, axis=0).astype(np.int16)
    scene = histogram(background.astype(np.uint8))
    colors = []
    shapes = []
    crops = []
    # The crossing fires near index 8. The background controls for fixed scenery.
    for index in range(3, 8):
        frame = frames[index]
        diff = np.max(np.abs(frame - background), axis=2)
        foreground = (diff > 32).astype(np.uint8)
        foreground = cv2.morphologyEx(foreground, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        _, labels, stats, centers = cv2.connectedComponentsWithStats(foreground)
        if len(stats) < 2:
            continue
        label = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
        left, top, w, h, area = stats[label]
        if area < 24 or area > frame.shape[0] * frame.shape[1] * 0.05:
            continue
        colors.append(histogram(frame, (labels == label).astype(np.uint8)))
        if encode is not None:
            crop = frame[max(0, top-6):top+h+6, max(0, left-6):left+w+6]
            crops.append(cv2.resize(crop[:, :, ::-1], (256, 256)))
        x, y = centers[label]
        shapes.append([x/480, y/270, w/480, h/270, area/(w*h)])
    if len(colors) < 2:
        return {"background": scene}
    features = {
        "background": scene,
        "color": np.mean(colors, axis=0),
        "motion": np.r_[np.mean(shapes, axis=0), np.std(shapes, axis=0)],
    }
    if crops:
        features["embedding"] = encode(crops)
    return features


def rank_visual(visual, pool, target, mode):
    import numpy as np
    feature = visual.get(target["id"], {}).get(mode)
    if feature is None:
        return []
    scores = defaultdict(list)
    for row in pool:
        known = visual.get(row["id"], {}).get(mode)
        if known is None:
            continue
        if mode == "motion":
            distance = np.linalg.norm(feature - known)
        elif mode == "embedding":
            distance = 1 - feature @ known
        else:
            distance = 1 - np.sqrt(feature * known).sum()
        scores[row["diver"]].append(distance)
    return sorted(scores, key=lambda diver: sum(sorted(scores[diver])[:2]) / min(2, len(scores[diver])))


def fusion(a, b):
    scores = Counter()
    for ranking in (a, b):
        for i, diver in enumerate(ranking):
            scores[diver] += 1 / (2 + i)
    return list(sorted(scores, key=lambda diver: -scores[diver]))


def report(rows):
    for name, scores in rows.items():
        n = len(scores)
        coverage = sum(r is not None for r in scores)
        top1 = scores.count(0)
        top3 = sum(r is not None and 0 <= r < 3 for r in scores)
        print(f"{name:42} n={n:3} coverage={coverage:3} top1={top1:3} ({top1/n:5.1%}) top3={top3:3} ({top3/n:5.1%})")


def evaluate(clips, visual):
    by_key = defaultdict(list)
    counts = defaultdict(list)
    slices = defaultdict(lambda: defaultdict(list))
    for clip in clips:
        by_key[clip["key"]].append(clip)
    anchors = defaultdict(list)
    revisit = defaultdict(list)
    linked = {r["diver"] for r in clips if r["linked"] == "t"}
    for group in by_key.values():
        group.sort(key=lambda r: (r["t"], r["id"]))
        for index, target in enumerate(group):
            prior = [r for r in group[:index] if target["t"]-r["t"] >= 2]
            past = [r for r in prior if target["t"]-r["t"] <= 900]
            rotation = rank_temporal(prior, target)
            retrospective = [r for r in group if abs(target["t"]-r["t"]) >= 2]
            ranked = {
                "All / session frequency": [d for d, _ in Counter(r["diver"] for r in past).most_common()],
                "All / app rotation (prior only)": rotation,
                "All / previous-diver transition": rank_transition(prior, target, rotation),
                "All / app rotation (both sides)": rank_temporal(retrospective, target),
            }
            if target["linked"] == "t":
                ranked["Linked / rotation before filtering"] = rotation
                ranked["Linked / rotation (prior only)"] = [d for d in rotation if d in linked]
            measured = visual.get(target["id"], {})
            appearance_history = [r for r in past if r["video"] == target["video"]]
            if "color" in measured:
                color = rank_visual(visual, appearance_history, target, "color")
                ranked.update({
                    "Visual sample / prior rotation": rotation,
                    "Visual sample / background control": rank_visual(visual, appearance_history, target, "background"),
                    "Visual sample / foreground color": color,
                    "Visual sample / motion and shape": rank_visual(visual, appearance_history, target, "motion"),
                    "Visual sample / rotation + color": fusion(rotation, color),
                })
                if color and color[:1] == rotation[:1]:
                    ranked["Visual sample / color and rotation agree"] = color
                if "embedding" in measured:
                    embedding = rank_visual(visual, appearance_history, target, "embedding")
                    ranked["Visual sample / MobileNet embedding"] = embedding
                    ranked["Visual sample / rotation + MobileNet"] = fusion(rotation, embedding)
                gallery = [r for r in clips if r["key"] != target["key"]
                           and r["recorded_at"] and target["recorded_at"]
                           and r["recorded_at"][:10] < target["recorded_at"][:10]
                           and r["linked"] == "t" and r["id"] in visual and "color" in visual[r["id"]]]
                if target["linked"] == "t" and any(r["diver"] == target["diver"] for r in gallery):
                    ranked["Cross-session / color"] = rank_visual(visual, gallery, target, "color")
                    ranked["Cross-session / gallery frequency"] = [
                        diver for diver, _ in Counter(r["diver"] for r in gallery).most_common()
                    ]
                    if "embedding" in measured:
                        ranked["Cross-session / MobileNet"] = rank_visual(visual, gallery, target, "embedding")
            if rotation and ranked["All / previous-diver transition"][:1] == rotation[:1]:
                ranked["All / rotation and transition agree"] = rotation
            for name, pool in (
                ("Revisit / 80% confirmed, earlier only", prior),
                ("Revisit / 80% confirmed, both sides", retrospective),
            ):
                if len(group) < 10:
                    continue
                withheld = {r["id"] for r in group[index % 5::5]}
                ranking = rank_temporal([r for r in pool if r["id"] not in withheld], target)
                rank = ranking.index(target["diver"]) if target["diver"] in ranking else (-1 if ranking else None)
                revisit[name].append(rank)
            for stride in (3, 5, 8):
                if len(group) < 2 * stride:
                    continue
                for phase in range(stride):
                    if index % stride == phase:
                        continue
                    seed = [r for i, r in enumerate(group) if i % stride == phase and abs(r["t"]-target["t"]) >= 2]
                    ranking = rank_temporal(seed, target)
                    rank = ranking.index(target["diver"]) if target["diver"] in ranking else (-1 if ranking else None)
                    anchors[f"One confirmed clip in {stride}"].append(rank)
            for name, ranking in ranked.items():
                rank = ranking.index(target["diver"]) if target["diver"] in ranking else (-1 if ranking else None)
                counts[name].append(rank)
                slices[target["video"]][name].append(rank)
    report(counts)
    print("\nPeriodic anchor replay (all phase offsets, non-independent trials)")
    report(anchors)
    print("\nRevisit replay (20% held back, all phase offsets)")
    report(revisit)
    for video, results in sorted(slices.items()):
        print(f"\nRecording {video}")
        report(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clips")
    parser.add_argument("frames", nargs="?")
    parser.add_argument("--mobilenet", action="store_true")
    args = parser.parse_args()
    encode = create_encoder() if args.mobilenet else None
    visual = {}
    if args.frames:
        with open(args.frames) as stream:
            for line in stream:
                clip_id, data = json.loads(line)
                if data:
                    features = visual_features(base64.b64decode(data), encode)
                    if features:
                        visual[clip_id] = features
    print(f"Decoded usable frames for {len(visual)} clips, foreground for {sum('color' in f for f in visual.values())}")
    evaluate(load_clips(args.clips), visual)
