"""Simulate one review sitting where sure clips sort themselves.

The reviewer names one clip at a time. After each answer, every unnamed clip
that is close to one named diver and far from the others is assigned without a
tap. Only human answers serve as references. Earlier dates can pre-sort clips
before the first tap. Thresholds are chosen on development dates only.

Aggregate counts only on stdout.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

REJECT = "reject"


@dataclass
class Day:
    """One recording date: every reviewed candidate, embedded or not."""

    total: int
    labels: list[str]  # diver id or REJECT, for clips with crops
    sure: list[bool]  # extractor did not doubt the subject
    same: np.ndarray  # cosine between clips of the day, centred on the day
    past: np.ndarray  # cosine to confirmed clips of earlier dates
    past_labels: list[str]


def pooled(path: Path) -> dict[int, np.ndarray]:
    with np.load(path) as archive:
        ids, x = archive["ids"], archive["x"]
    out = {}
    for clip in np.unique(ids):
        mean = x[ids == clip].mean(axis=0)
        out[int(clip)] = mean / max(float(np.linalg.norm(mean)), 1e-9)
    return out


def centred(rows: np.ndarray) -> np.ndarray:
    rows = rows - rows.mean(axis=0)
    return rows / np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-9)


def best_two(scores: np.ndarray, labels: list[str], nearest: int, least: int):
    """Top diver by the mean of its nearest references, and the runner-up score."""
    by = defaultdict(list)
    for score, label in zip(scores, labels, strict=True):
        if label != REJECT:
            by[label].append(float(score))
    ranked = sorted(((np.mean(sorted(v, reverse=True)[:nearest]), len(v), d) for d, v in by.items()), reverse=True)
    if not ranked or ranked[0][1] < least:
        return None
    return ranked[0][2], ranked[0][0], ranked[1][0] if len(ranked) > 1 else -1.0


def review(day: Day, score: float, margin: float, past_score: float | None = None, past_margin: float = 0.0,
           nearest: int = 3, least: int = 2, trusted: bool = True) -> Counter:
    count = len(day.labels)
    human: dict[int, str] = {}
    auto: dict[int, str] = {}
    if past_score is not None and day.past_labels:
        for clip in range(count):
            hit = best_two(day.past[clip], day.past_labels, nearest, least) if day.sure[clip] else None
            if hit and hit[1] >= past_score and hit[1] - hit[2] >= past_margin:
                auto[clip] = hit[0]
    from_past = len(auto)
    while len(human) + len(auto) < count:
        rest = [c for c in range(count) if c not in human and c not in auto]
        named = list(human)
        # Ask about the clip least like anything already named.
        ask = min(rest, key=lambda c: day.same[c, named].max()) if named else rest[0]
        human[ask] = day.labels[ask]
        # A doubted clip is named by hand but is no reference: its picture may show someone else.
        refs = [c for c in named + [ask] if day.sure[c] or not trusted]
        labels = [human[c] for c in refs]
        for clip in rest:
            if clip == ask or not day.sure[clip]:
                continue
            hit = best_two(day.same[clip, refs], labels, nearest, least)
            if hit and hit[1] >= score and hit[1] - hit[2] >= margin:
                auto[clip] = hit[0]
    return Counter(total=day.total, no_crops=day.total - count, human=len(human), auto=len(auto), from_past=from_past,
                   right=sum(day.labels[c] == d for c, d in auto.items()),
                   rejects_assigned=sum(day.labels[c] == REJECT for c in auto))


def wilson(right: int, total: int, z: float = 1.96) -> float:
    if not total:
        return 0.0
    p = right / total
    centre = p + z * z / (2 * total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return (centre - spread) / (1 + z * z / total)


def load(rows_path: Path, emb: Path, indexes: list[Path], test_from: str, min_conf: float = 0.0, skip_ambiguous: bool = False,
         late_conf: float = 0.0):
    with rows_path.open(newline="") as source:
        rows = {int(r["id"]): r for r in csv.DictReader(source)}
    doubt = set()
    for path in indexes:
        with path.open() as source:
            for line in source:
                item = json.loads(line)
                # "late" marks crops from a looser second extraction pass.
                floor = max(min_conf, late_conf) if item.get("late") else min_conf
                low = item.get("subject_conf") is not None and item["subject_conf"] < floor
                if item.get("loose_scale") or low or (skip_ambiguous and item.get("ambiguous")):
                    doubt.add(item["id"])
    full = pooled(emb)
    folds = {p.stem: pooled(p) for p in sorted(emb.with_suffix(".folds").glob("*.npz"))}
    by_date = defaultdict(list)
    for clip, row in rows.items():
        if row["triage_status"] == "rejected" or (row["triage_status"] == "kept" and row["diver"]):
            by_date[row["recorded_at"][:10]].append(clip)
    days = {}
    for date in sorted(by_date):
        # A development date uses the model trained without it.
        vectors = full if date >= test_from else folds.get(date)
        if vectors is None:
            continue
        clips = sorted((c for c in by_date[date] if c in vectors), key=lambda c: (rows[c]["recorded_at"], float(rows[c]["t"])))
        if not clips:
            continue
        own = centred(np.stack([vectors[c] for c in clips]))
        past_rows, past_labels = [], []
        for earlier in sorted(by_date):
            if earlier >= date:
                break
            kept = [c for c in by_date[earlier] if c in vectors and rows[c]["diver"]]
            if len(kept) >= 2:
                past_rows.append(centred(np.stack([vectors[c] for c in kept])))
                past_labels += [rows[c]["diver"] for c in kept]
        past = own @ np.concatenate(past_rows).T if past_rows else np.zeros((len(clips), 0))
        days[date] = Day(len(by_date[date]), [rows[c]["diver"] or REJECT for c in clips], [c not in doubt for c in clips],
                         own @ own.T, past, past_labels)
    return days


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--emb", type=Path, required=True, help="archive with a sibling .folds directory")
    parser.add_argument("--index", type=Path, nargs="*", default=[])
    parser.add_argument("--test-from", default="2026-12-08")
    parser.add_argument("--targets", type=float, nargs="*", default=[.99, .97])
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--min-conf", type=float, default=0.0, help="send clips below this subject confidence to the reviewer")
    parser.add_argument("--skip-ambiguous", action="store_true")
    parser.add_argument("--late-conf", type=float, default=0.0, help="confidence floor for clips marked late in the index")
    args = parser.parse_args()
    days = load(args.rows, args.emb, args.index, args.test_from, args.min_conf, args.skip_ambiguous, args.late_conf)
    dev = [d for name, d in days.items() if name < args.test_from]
    test = [d for name, d in days.items() if name >= args.test_from]

    def total(group, *rule):
        out = Counter()
        for day in group:
            out.update(review(day, *rule))
        return out

    grid = list(itertools.product((.4, .5, .6), (.2, .3, .4, .5, .6)))
    past_grid = [(None, 0.0)] + (list(itertools.product((.4, .5, .6, .7), (.2, .3, .4))) if args.history else [])
    report = {"dev_dates": len(dev), "test_dates": len(test), "rules": []}
    for target in args.targets:
        best = None
        for rule in grid:
            found = total(dev, *rule)
            if found["auto"] and found["right"] / found["auto"] >= target and (best is None or found["human"] < best[1]["human"]):
                best = (rule, found)
        if best is None:
            report["rules"].append({"target": target, "rule": None})
            continue
        rule = best[0]
        for past in past_grid[1:]:
            found = total(dev, *rule, *past)
            if found["right"] / found["auto"] >= target and found["human"] < best[1]["human"]:
                best = ((*rule, *past), found)
        entry = {"target": target, "rule": best[0]}
        for name, group in (("dev", dev), ("test", test)):
            found = total(group, *best[0])
            entry[name] = {**found, "precision": round(found["right"] / max(found["auto"], 1), 4),
                           "precision_low": round(wilson(found["right"], found["auto"]), 4),
                           "taps_saved": round(1 - (found["human"] + found["no_crops"]) / max(found["total"], 1), 4)}
        report["rules"].append(entry)
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
