"""Chronological replay of two alternative models of dive order."""
import argparse
from collections import Counter, defaultdict
from statistics import median

from replay import load_clips, rank_temporal, report


def scheduled_order(prior, target, rotation):
    visits = defaultdict(list)
    for row in prior:
        visits[row["diver"]].append(row["t"])
    gaps = {d: [b-a for a, b in zip(times, times[1:])] for d, times in visits.items()}
    all_gaps = [gap for values in gaps.values() for gap in values]
    if len(all_gaps) < 3:
        return rotation
    period = median(all_gaps)
    positions = {d: i for i, d in enumerate(rotation)}
    scores = {}
    for diver, times in visits.items():
        local = gaps[diver][-3:]
        cycle = (sum(local) + 2 * period) / (len(local) + 2)
        elapsed = target["t"] - times[-1]
        scores[diver] = abs(elapsed - cycle) / cycle
    return sorted(rotation, key=lambda d: (scores[d], positions[d]))


def order_model(prior, rotation):
    """Match the last two confirmed divers and back off to rotation."""
    if len(prior) < 3:
        return rotation
    sequence = [r["diver"] for r in prior]
    previous_two = sequence[-2:]
    matches = Counter(c for a, b, c in zip(sequence, sequence[1:], sequence[2:])
                      if [a, b] == previous_two)
    return sorted(rotation, key=lambda d: -matches[d])


def evaluate(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["key"]].append(row)
    results = defaultdict(list)
    for group in groups.values():
        group.sort(key=lambda r: (r["t"], r["id"]))
        for i, target in enumerate(group):
            prior = [r for r in group[:i] if 2 <= target["t"] - r["t"] <= 900]
            rotation = rank_temporal(prior, target)
            choices = {
                "All / app rotation": rotation,
                "All / estimated next personal turn": scheduled_order(prior, target, rotation),
                "All / previous two divers": order_model(prior, rotation),
            }
            for name, ranked in choices.items():
                results[name].append(ranked.index(target["diver"]) if target["diver"] in ranked
                                     else -1 if ranked else None)
    report(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clips")
    args = parser.parse_args()
    evaluate(load_clips(args.clips))
