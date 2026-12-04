"""Freeze calibration on older sessions and test on the two most recent dates."""
import argparse
import json
from pathlib import Path

from replay import load_clips, rank_temporal
from self_evaluate import (bootstrap_groups, clip_vector, estimate, normalize_per_recording,
                           read_inputs, summarize, threshold_from_other_sessions)


def fit_evaluate(clips, labels, vectors, fitting, testing, adapt, scope):
    predictions, all_queries = {}, []
    if not adapt:
        return estimate(labels, vectors, fitting, testing), list(testing)
    target = {c: clips[c] for c in testing}
    for queries, seeds in bootstrap_groups(target, labels, vectors, 2, scope):
        history = [c for c in fitting if clips[c]["recorded_at"][:10] < clips[seeds[0]]["recorded_at"][:10]]
        all_queries.extend(queries)
        predictions.update(estimate(labels, vectors, history + seeds, queries, seeds))
    return predictions, all_queries


def score_rotation(path, queries):
    all_clips = load_clips(path)
    self_ids = {row["diver"] for row in all_clips if row["is_self"] == "t"}
    if len(self_ids) != 1:
        raise ValueError(f"Expected one explicitly linked self identity, found {len(self_ids)}")
    target = next(iter(self_ids))
    values = {}
    for q in all_clips:
        if q["id"] not in queries:
            continue
        past = [r for r in all_clips if r["key"] == q["key"] and 2 <= q["t"] - r["t"] <= 900]
        rotation = rank_temporal(past, q)
        values[q["id"]] = 1 / (1 + rotation.index(target)) if target in rotation else 0
    return values


def compare_rotation(labels, probabilities, target, rotation):
    rotation = {c: rotation[c] for c in target if c in rotation}
    accepted = {c for c, value in rotation.items() if value == 1}
    average = {c: .75 * value + .25 * probabilities.get(c, .5) for c, value in rotation.items()}
    agreed = {c for c in accepted if probabilities.get(c, 0) >= .5}
    extended = accepted | {c for c, p in probabilities.items() if p >= .90}
    return {
        "rotation": summarize(labels, rotation, target),
        "weighted_sort": summarize(labels, average, target),
        "both_rotation_and_visual": summarize(labels, probabilities, target, agreed)["thresholds"]["threshold_from_history"]
            if probabilities and len({labels[c] for c in probabilities}) == 2 else None,
        "rotation_or_high_visual": summarize(labels, average, target, extended)["thresholds"]["threshold_from_history"]
            if len({labels[c] for c in average}) == 2 else None,
    }


def evaluate_model(clips, labels, vectors, dates, adapt, rotation, scope):
    holdout = [c for c in clips if clips[c]["recorded_at"][:10] in dates]
    heldout_ids = set(holdout)
    training = [c for c in clips if c not in heldout_ids]
    calibration = {}
    for date in sorted({clips[c]["recorded_at"][:10] for c in training}):
        validation = [c for c in training if clips[c]["recorded_at"][:10] == date]
        held = set(validation)
        others = [c for c in training if c not in held]
        preds, _ = fit_evaluate(clips, labels, vectors, others, validation, adapt, scope)
        calibration.update(preds)
    cutoff = threshold_from_other_sessions(labels, calibration)
    predictions, target = fit_evaluate(clips, labels, vectors, training, holdout, adapt, scope)
    result = {
        "calibration": summarize(labels, calibration, training),
        "cutoff": cutoff,
        "holdout": summarize(labels, predictions, target, {c for c, p in predictions.items() if p >= cutoff}),
    }
    result["rotation_context"] = compare_rotation(labels, predictions, target, rotation)
    result["by_date"] = {
        date: summarize(labels, {c: p for c, p in predictions.items()
                                if clips[c]["recorded_at"][:10] == date},
                        [c for c in target if clips[c]["recorded_at"][:10] == date])
        for date in dates
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path)
    parser.add_argument("features", type=Path)
    parser.add_argument("--clip-ids", type=Path)
    parser.add_argument("--dates", nargs=2, required=True)
    parser.add_argument("--seed-scope", choices=("video", "session"), default="video")
    args = parser.parse_args()
    clips, features = read_inputs(args)
    labels = {c: int(r["is_self"] == "t") for c, r in clips.items()}
    rotation = score_rotation(args.labels, set(clips))
    for mode in ("warm_pixels", "palette", "trajectory", "embedding", "full"):
        raw = {c: v for c in clips if (v := clip_vector(features, c, mode, "person")) is not None}
        if not raw:
            continue
        vectors = normalize_per_recording(clips, raw) if mode != "embedding" else raw
        for seeds in (0, 2):
            result = evaluate_model(clips, labels, vectors, set(args.dates), adapt=seeds == 2, rotation=rotation, scope=args.seed_scope)
            print(json.dumps({"mode": mode, "examples_per_class": seeds, **result}), flush=True)


if __name__ == "__main__":
    main()
