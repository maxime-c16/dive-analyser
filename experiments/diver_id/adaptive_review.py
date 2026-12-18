"""Offline batch review with recording calibration and simulated human enrollment."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity
from threadpoolctl import threadpool_limits

from automatic_review import atomic_private, load_rows, read_tiles, read_tracks, split_day
from virtual_diver import metrics, populations, rates, search


@dataclass(frozen=True)
class Match:
    diver: int
    top_three: tuple
    accept: bool


def views(rows, vectors):
    """Use only the unlabeled recording batch to estimate lighting and background."""
    x = np.stack([vectors[c.id] for c in rows])
    videos = np.array([c.video for c in rows])
    blocks = [x[:, :15], x[:, 15:123]]
    if x.shape[1] >= 384:
        blocks.append(x[:, -384:])
    for block in blocks:
        centered = block - np.median(block, axis=0)
        for video in np.unique(videos):
            idx = videos == video
            if idx.sum() >= 6:
                centered[idx] = block[idx] - np.median(block[idx], axis=0)
        scale = np.std(centered, axis=0)
        yield np.clip(centered / np.maximum(scale, scale.mean()*.5 + 1e-6), -4, 4)


def enroll(batch, vectors, count):
    """Select diverse examples before revealing any labels, with temporal spread."""
    eligible = sorted((c for c in batch if c.id in vectors), key=lambda c: c.time)
    if not eligible or not count:
        return []
    similarity = np.mean([cosine_similarity(x) for x in views(eligible, vectors)], axis=0)
    # A representative first example, then examples far from those already reviewed.
    density = np.sort(similarity, axis=1)[:, -4:].mean(1)
    times = np.array([c.time for c in eligible])
    temporal = np.exp(-np.abs(times[:, None]-times)/120)
    chosen = []
    score = density.copy()
    for _ in range(min(count, len(eligible))):
        chosen.append(int(score.argmax()))
        score = .4*density - (.7*similarity[:, chosen]+.3*temporal[:, chosen]).max(1)
        score[chosen] = -np.inf
    return [eligible[i] for i in chosen]


def predict(refs, queries, vectors):
    refs = [c for c in refs if c.diver and c.status == 'kept' and c.id in vectors]
    targets = [c for c in queries if c.id in vectors]
    if not targets or len({c.diver for c in refs}) < 3:
        return {}
    if {r.id for r in refs} & {q.id for q in targets}:
        raise ValueError('Overlapping queries and references')
    n = len(refs)
    # Compare one feature family at a time so embedding dimensionality cannot
    # drown out the foreground palette. Never fit a cutoff on query labels.
    channels = np.stack([cosine_similarity(x, x[:n]) for x in views(refs+targets, vectors)])
    similarities = channels.mean(0)
    labels = np.array([r.diver for r in refs])
    identities = np.unique(labels)
    scores, cutoffs, votes, support = [], [], [], []
    for identity in identities:
        same = labels == identity
        nearest = np.sort(similarities[:, same], axis=1)[:, -3:]
        score = nearest.mean(1)
        # Each other confirmed identity acts as an impostor. The best
        # impostor must be beaten even when a profile wins by a large margin.
        cutoffs.append(max(.15, score[:n][~same].max()))
        scores.append(score[n:])
        votes.append(np.sort(channels[:, n:, same], axis=2)[:, :, -3:].mean(2))
        support.append(int(same.sum()))
    scores = np.stack(scores, axis=1)
    votes = np.stack(votes, axis=2).argmax(2)
    result = {}
    for i, q in enumerate(targets):
        if any(c.session == q.session and abs(c.time-q.time) <= 2 for c in refs):
            continue
        order = np.argsort(-scores[i], kind='stable')
        best, second = order[:2]
        accept = (support[best] >= 3 and scores[i, best] > cutoffs[best]
                  and scores[i, best]-scores[i, second] >= .1
                  and (votes[:, i] == best).sum() >= 2)
        result[q.id] = Match(int(identities[best]), tuple(identities[order[:3]]), bool(accept))
    return result


def consensus(refs, queries, vectors):
    primary = predict(refs, queries, vectors)
    previous, _ = search(refs, queries, vectors)
    return {key: Match(hit.diver, hit.top_three,
                       hit.accept and key in previous and previous[key].accept
                       and hit.diver == previous[key].diver)
            for key, hit in primary.items()}


def verified_by(second_view):
    def check(refs, queries, vectors):
        first = predict(refs, queries, vectors)
        other = predict(refs, queries, second_view)
        return {key: Match(hit.diver, hit.top_three,
                           hit.accept and key in other and other[key].diver == hit.diver)
                for key, hit in first.items()}
    return check


def enrollment_queue(rows, previews, budget):
    """Private candidates for a human to label, with no identity preselected."""
    if budget < 1:
        raise ValueError('Positive enrollment budget required')
    pending = [c for c in rows if c.status == 'pending' and not c.diver
               and not c.skipped and c.version['etag']]
    batches = []
    for video in sorted({c.video for c in pending}):
        batch = [c for c in pending if c.video == video]
        batches.append(enroll(batch, previews, budget))
    # Interleave cameras, respecting a single overall operator budget.
    return [batch[i].version for i in range(budget) for batch in batches if i < len(batch)][:budget]


def evaluate(splits, vectors, fraction=0, *, local=False, diverse=True, model=predict,
             query_vectors=None):
    queries, unknown, hits, errors, groups = [], [], {}, {}, {}
    reviewed = newly_enrolled = 0
    library = vectors
    for history, batch in splits:
        if not batch:
            continue
        if query_vectors is not None:
            vectors = {r.id: library[r.id] for r in history if r.id in library}
            vectors.update({q.id: query_vectors[q.id] for q in batch if q.id in query_vectors})
        count = int(len(batch)*fraction)
        seeds = enroll(batch, vectors, count) if diverse else batch[:count]
        chosen = {c.id for c in seeds}
        remaining = [c for c in batch if c.id not in chosen]
        reviewed += len(seeds)
        newly_enrolled += len({c.diver for c in seeds if c.diver} - {c.diver for c in history})
        refs = ([] if local else history) + [c for c in seeds if c.diver]
        queries.extend(remaining)
        hits.update(model(refs, remaining, vectors))
        cohort = populations(refs, remaining, vectors)
        groups.update(cohort)
        for diver in {c.diver for c in remaining if cohort[c.id] == 'represented'}:
            # Keep the entire unlabeled query batch during recording normalization.
            trial = model([r for r in refs if r.diver != diver], remaining, vectors)
            for c in remaining:
                if c.diver == diver:
                    unknown.append(c)
                    if c.id in trial:
                        errors[c.id] = trial[c.id]
    report = metrics(queries, hits, groups, lambda hit: hit.accept)
    report.update(reviewed=reviewed, enrolled=newly_enrolled,
                  withheld=rates(unknown, errors, {i for i, hit in errors.items() if hit.accept}))
    return report


def run(rows, tiles, tracks, previews, followed, original):
    days = sorted({c.day for c in rows if c.diver})[-3:]
    splits = [split_day(rows, day, 0, strict=True) for day in days]
    report = {'cold': evaluate(splits, tiles)}
    paired = [(refs, [q for q in batch if q.diver and q.id in previews]) for refs, batch in splits]
    report['preview'] = evaluate(paired, tiles, query_vectors=previews)
    for fraction in (.25, .5):
        for diverse in (False, True):
            report[f'tiles_{fraction}_{diverse}'] = evaluate(splits, tiles, fraction, diverse=diverse)
    videos = {c.video for c in rows if c.id in tracks and c.diver}
    local = [([], sorted((c for c in rows if c.video == v and c.status in ('kept', 'rejected')),
                         key=lambda c: (c.time, c.id))) for v in sorted(videos)]
    report['tracks_half'] = evaluate(local, tracks, .5, local=True, diverse=False)
    report['tracks_consensus'] = evaluate(local, tracks, .5, local=True, diverse=False, model=consensus)
    for diverse in (False, True):
        for fraction in (.25, .5):
            report[f'local_{fraction}_{diverse}'] = evaluate(
                splits, tiles, fraction, local=True, diverse=diverse)
    if followed:
        # Same labeled preview subset, identical chronological human examples.
        subset = [([], [c for c in batch if c.id in previews and c.diver]) for _, batch in splits]
        for name, source in [('strobe', previews), ('follow', followed), ('original', original),
                             ('follow_color', {k: v[:123] for k, v in followed.items()})]:
            report[name] = evaluate(subset, source, .5, local=True, diverse=False)
        report['motion_veto'] = evaluate(subset, original, .5, local=True, diverse=False,
                                         model=verified_by(followed))
        report['strobe_veto'] = evaluate(subset, original, .5, local=True, diverse=False,
                                         model=verified_by(previews))
        paired = {k: v for k, v in followed.items() if k in previews}
        report['follow_consensus'] = evaluate(subset, paired, .5, local=True, diverse=False, model=consensus)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('rows', 'history', 'observations', 'previews', 'followed'):
        parser.add_argument('--'+key, type=Path, required=key != 'followed')
    parser.add_argument('--original', type=Path)
    parser.add_argument('--enrollment-output', type=Path)
    parser.add_argument('--budget', type=int, default=8)
    args = parser.parse_args()
    if bool(args.followed) != bool(args.original):
        parser.error('Supply both tracked archives for paired replay')
    rows = load_rows(args.rows)
    followed, original = {}, {}
    if args.followed:
        with np.load(args.original, allow_pickle=False) as data:
            original = {int(k): data[k] for k in data.files}
        with np.load(args.followed, allow_pickle=False) as data:
            followed = {int(k): data[k] for k in data.files}
        if original.keys() != followed.keys():
            raise ValueError('Different track sets')
        if any(x.shape != (507,) or not np.isfinite(x).all() for source in (original, followed) for x in source.values()):
            raise ValueError('Invalid tracked descriptors')
    previews = read_tiles(args.previews)
    if args.enrollment_output:
        queue = enrollment_queue(rows, previews, args.budget)
        atomic_private(args.enrollment_output, dict(mode='human-review', candidates=queue))
    with threadpool_limits(1):
        print(json.dumps(run(rows, read_tiles(args.history), read_tracks(args.observations, rows),
                             previews, followed, original), allow_nan=False, indent=2))
