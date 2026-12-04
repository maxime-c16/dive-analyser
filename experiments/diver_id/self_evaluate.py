"""Evaluate and compare a binary reference profile without mixing recording sessions."""
import argparse
from collections import defaultdict
import csv
from datetime import datetime
import json
from pathlib import Path

import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

MODES = {
    "warm_pixels": ("skin",),
    "palette": ("skin", "palette"),
    "trajectory": ("geometry",),
    "embedding": ("dino",),
    "palette_and_trajectory": ("skin", "palette", "geometry"),
    "full": ("skin", "palette", "geometry", "dino"),
}


def read_inputs(args):
    with open(args.features) as stream:
        features = dict(json.loads(line) for line in stream)
    selected = set(json.loads(args.clip_ids.read_text())) if args.clip_ids else set(features)
    with open(args.labels, newline="") as stream:
        clips = {int(r["id"]): r for r in csv.DictReader(stream) if int(r["id"]) in selected}
    return clips, features


def clip_vector(features, clip, mode, route):
    item = features.get(clip, {})
    if route == "person_or_motion":
        item = item.get("person") or item.get("motion")
    else:
        item = item.get(route)
    if not item or any(not item[key] for key in MODES[mode]):
        return None
    return np.concatenate([item[key] for key in MODES[mode]])


def normalize_per_recording(clips, vectors):
    """Use a batch median as an unlabeled reference, independently per recording."""
    groups = defaultdict(list)
    for clip in vectors:
        groups[clips[clip]["video"]].append(clip)
    result = {}
    for ids in groups.values():
        values = np.stack([vectors[clip] for clip in ids])
        # Entirely missing coordinates remain missing for the training-fold imputer.
        with np.errstate(invalid="ignore"):
            median = np.ma.median(np.ma.masked_invalid(values), axis=0).filled(np.nan)
        for clip, value in zip(ids, values):
            result[clip] = np.r_[value, value - median]
    return result


def fit_model(labels, vectors, references, upweight=()):
    references = [clip for clip in references if clip in vectors]
    if len({labels[clip] for clip in references}) < 2:
        return None
    model = make_pipeline(
        SimpleImputer(strategy="median", keep_empty_features=True),
        StandardScaler(),
        LogisticRegression(C=.08, class_weight="balanced", max_iter=500),
    )
    x = np.stack([vectors[clip] for clip in references])
    y = [labels[clip] for clip in references]
    weights = [6 if clip in upweight else 1 for clip in references]
    model.fit(x, y, logisticregression__sample_weight=weights)
    return model


def estimate(labels, vectors, references, queries, upweight=()):
    queries = [clip for clip in queries if clip in vectors]
    if not queries:
        return {}
    model = fit_model(labels, vectors, references, upweight)
    if model is None:
        return {}
    scores = model.predict_proba(np.stack([vectors[clip] for clip in queries]))[:, 1]
    return {clip: float(score) for clip, score in zip(queries, scores)}


def threshold_from_other_sessions(labels, scores):
    """Choose precision-oriented cutoff using other sessions' predictions only."""
    ranked = sorted(scores, key=scores.get, reverse=True)
    total_hits = 0
    chosen = 1.01
    for rank, clip in enumerate(ranked, 1):
        total_hits += labels[clip]
        if rank >= 8 and total_hits / rank >= .90:
            chosen = scores[clip]
    return chosen


def evaluate_questions(clips, labels, vectors, earlier_only):
    sessions = defaultdict(list)
    for clip, row in clips.items():
        sessions[row["session"]].append(clip)
    histories = {
        group: [clip for clip in clips if clips[clip]["session"] != group
                and (not earlier_only or clips[clip]["recorded_at"][:10] < min(
                    clips[c]["recorded_at"][:10] for c in sessions[group]))]
        for group in sessions
    }
    oof = {}
    accepted = set()
    for group, queries in sessions.items():
        history = histories[group]
        if not history:
            continue
        training_predictions = {}
        for validation_group in {clips[c]["session"] for c in history}:
            train = [c for c in history if clips[c]["session"] != validation_group]
            validation = [c for c in history if clips[c]["session"] == validation_group]
            training_predictions.update(estimate(labels, vectors, train, validation))
        cutoff = threshold_from_other_sessions(labels, training_predictions)
        predicted = estimate(labels, vectors, history, queries)
        oof.update(predicted)
        accepted.update(c for c, score in predicted.items() if score >= cutoff)
    return oof, accepted


def bootstrap_groups(clips, labels, vectors, count, scope="video"):
    groups = defaultdict(list)
    epoch = datetime(1970, 1, 1)
    for clip, row in clips.items():
        groups[row[scope]].append(clip)
    for ids in groups.values():
        def recorded_time(clip):
            row = clips[clip]
            offset = (datetime.fromisoformat(row["recorded_at"]) - epoch).total_seconds()
            return offset + float(row["t"]), clip

        ids.sort(key=recorded_time)
        seeds = []
        tallies = [0, 0]
        for index, clip in enumerate(ids):
            label = labels[clip]
            if clip in vectors and tallies[label] < count:
                tallies[label] += 1
                seeds.append(clip)
            if min(tallies) >= count:
                yield ids[index+1:], seeds
                break


def evaluate_bootstrap(clips, labels, vectors, count):
    oof = {}
    targets = []
    for queries, seeds in bootstrap_groups(clips, labels, vectors, count):
        history = [c for c in clips
                   if clips[c]["recorded_at"][:10] < clips[seeds[0]]["recorded_at"][:10]]
        targets.extend(queries)
        predicted = estimate(labels, vectors, history + seeds, queries, seeds)
        oof.update(predicted)
    return oof, targets


def example_similarity(labels, vectors, seeds, queries, cosine):
    queries = [c for c in queries if c in vectors]
    if not queries:
        return {}
    x = np.stack([vectors[c] for c in seeds])
    q = np.stack([vectors[c] for c in queries])
    if cosine:
        similarities = q @ x.T
        distances = 1 - similarities
    else:
        imputer = SimpleImputer(strategy="median", keep_empty_features=True).fit(x)
        x, q = imputer.transform(x), imputer.transform(q)
        scale = np.maximum(np.std(x, axis=0), np.median(np.std(x, axis=0)) * .4 + 1e-4)
        distances = np.sqrt(np.mean(((q[:, None] - x[None, :]) / scale) ** 2, axis=2))
    match = np.array([labels[c] for c in seeds], dtype=bool)
    near_positive = distances[:, match].min(axis=1)
    near_negative = distances[:, ~match].min(axis=1)
    # A relative margin does not need a large positive gallery.
    scores = near_negative / np.maximum(near_negative + near_positive, 1e-8)
    return dict(zip(queries, map(float, scores)))


def measure_examples(clips, labels, vectors, mode, n):
    scores, targets = {}, []
    for queries, seeds in bootstrap_groups(clips, labels, vectors, n):
        targets.extend(queries)
        scores.update(example_similarity(labels, vectors, seeds, queries, cosine=mode == "embedding"))
    return summarize(labels, scores, targets)


def summarize(labels, scores, target_ids, accepted=None):
    if not scores:
        return {"scored": 0}
    positives = sum(labels[c] for c in target_ids)
    negatives = len(target_ids) - positives
    values = [labels[c] for c in scores]
    result = {
        "scored": len(scores), "targets": len(target_ids), "positive": positives, "negative": negatives,
    }
    if len(set(values)) < 2:
        return result
    result.update(auc=round(roc_auc_score(values, list(scores.values())), 4),
                  ap=round(average_precision_score(values, list(scores.values())), 4))
    selections = {"0.50": {c for c, score in scores.items() if score >= .5},
                  "0.75": {c for c, score in scores.items() if score >= .75},
                  "0.90": {c for c, score in scores.items() if score >= .90}}
    quota = max(1, round(len(target_ids) * .15))
    selections["first_15_percent"] = set(sorted(scores, key=scores.get, reverse=True)[:quota])
    if accepted is not None:
        selections["threshold_from_history"] = accepted
    result["thresholds"] = {}
    for name, ids in selections.items():
        tp = sum(labels[c] for c in ids)
        fp = len(ids) - tp
        result["thresholds"][name] = {
            "tp": tp, "fp": fp,
            "precision": round(tp / len(ids), 4) if ids else None,
            "recall": round(tp / positives, 4) if positives else None,
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path)
    parser.add_argument("features", type=Path)
    parser.add_argument("--clip-ids", type=Path)
    parser.add_argument("--skip-bootstrap", action="store_true")
    parser.add_argument("--earlier-only", action="store_true")
    args = parser.parse_args()
    clips, features = read_inputs(args)
    labels = {c: int(r["is_self"] == "t") for c, r in clips.items()}
    for route in ("person", "person_or_motion"):
        for mode in MODES:
            raw = {c: value for c in clips if (value := clip_vector(features, c, mode, route)) is not None}
            if not raw:
                continue
            transforms = {"raw": raw}
            if mode != "embedding":
                transforms["recording_relative"] = normalize_per_recording(clips, raw)
            for transform, vectors in transforms.items():
                scores, chosen = evaluate_questions(clips, labels, vectors, earlier_only=args.earlier_only)
                output = {"route": route, "mode": mode, "transform": transform,
                          "held_out_session": summarize(labels, scores, list(clips), chosen)}
                if not args.skip_bootstrap:
                    for n in (2, 4):
                        predictions, targets = evaluate_bootstrap(clips, labels, vectors, n)
                        output[f"seed_{n}_per_class"] = summarize(labels, predictions, targets)
                        if transform == "raw" and mode in ("warm_pixels", "palette", "embedding"):
                            output[f"nearest_{n}_per_class"] = measure_examples(clips, labels, vectors, mode, n)
                print(json.dumps(output), flush=True)


if __name__ == "__main__":
    main()
