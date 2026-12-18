"""Private, open-set DiverID review. No database or publication capability."""
import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics.pairwise import cosine_similarity
from threadpoolctl import threadpool_limits

import virtual_diver


@dataclass(frozen=True)
class Clip:
    id: int
    video: int
    day: str
    session: str
    time: float
    status: str
    diver: int | None
    reviewed: str
    version: dict
    skipped: bool = False


def load_rows(path):
    rows = []
    with path.open(newline='') as stream:
        for r in csv.DictReader(stream):
            if not r['hit'] or not r['recorded_at']:
                continue
            if r['triage_status'] == 'pending' and (r['diver'] or r['cut_start'] or r['cut_end']):
                continue
            version = dict(id=int(r['id']), video_id=int(r['video']), etag=r['etag'],
                           revision=int(r['cut_revision']), start_s=float(r['t']),
                           end_s=float(r['end_s']), detection_s=float(r['hit']))
            start = datetime.fromisoformat(r['recorded_at'])
            epoch = datetime(1970, 1, 1, tzinfo=timezone.utc if start.tzinfo else None)
            session = 's' + r['session'] if int(r['session']) else 'v' + r['video']
            time = (start - epoch).total_seconds() + version['detection_s']
            diver = int(r['diver']) if r['diver'] and r['triage_status'] == 'kept' else None
            rows.append(Clip(version['id'], version['video_id'], r['recorded_at'][:10],
                             session, time, r['triage_status'], diver, r['triaged_at'][:10],
                             version, bool(r['skipped_at'])))
    if len({c.id for c in rows}) != len(rows):
        raise ValueError('Duplicate clip IDs')
    counts = Counter((c.video, c.time) for c in rows)
    return [c for c in rows if counts[c.video, c.time] == 1]


def read_tracks(path, clips):
    if not path:
        return {}
    indexed = {c.id: c for c in clips}
    result = {}
    for item in json.loads(path.read_text()):
        clip = indexed.get(item['id'])
        if clip is None or item['video'] != clip.video:
            continue
        meta = json.loads(item['candidate'])
        if not clip.version['etag'] or not all(
            meta.get(k) == v if not isinstance(v, float)
            else isinstance(meta.get(k), (int, float)) and abs(meta[k] - v) < .001
            for k, v in clip.version.items()
        ):
            continue
        vector = np.array(json.loads(item['features']), dtype=float)
        if vector.shape == (133,) and np.isfinite(vector[10:]).all():
            result[clip.id] = vector[10:]
    return result


def read_tiles(path):
    with np.load(path, allow_pickle=False) as data:
        vectors = {int(k): data[k] for k in data.files}
    if any(v.shape != (519,) or not np.isfinite(v).all() for v in vectors.values()):
        raise ValueError('Expected finite strobe descriptors including DINOv2')
    return vectors


def channels(refs, queries, vectors, blocks):
    # Each view is compared only to its own feature space. A missing track
    # must not resemble a zero vector or disappear from the evaluation.
    valid = [i for i, c in enumerate(refs) if c.id in vectors]
    targets = [i for i, c in enumerate(queries) if c.id in vectors]
    for block in blocks:
        table = np.full((len(queries), len(refs)), np.nan)
        if targets and len(valid) >= 2:
            x = np.stack([vectors[refs[i].id][block] for i in valid])
            q = np.stack([vectors[queries[i].id][block] for i in targets])
            center = x.mean(axis=0)
            std = x.std(axis=0)
            scale = np.maximum(std, max(1e-6, .2 * std.mean()))
            table[np.ix_(targets, valid)] = cosine_similarity(
                np.clip((q-center)/scale, -4, 4), np.clip((x-center)/scale, -4, 4))
        yield table


def gallery(refs, queries, tiles, tracks):
    """Compare every query against each confirmed diver, including rare competitors."""
    if not queries or not refs:
        return []
    if {r.id for r in refs} & {q.id for q in queries}:
        raise ValueError('A query cannot be its own reference')
    by_diver = defaultdict(list)
    for i, r in enumerate(refs):
        if r.status != 'kept' or not r.diver:
            raise ValueError('Training requires confirmed solo clips')
        by_diver[r.diver].append(i)
    tables = [*channels(refs, queries, tiles, [slice(15, 123), slice(0, 15),
                                              slice(135, None), slice(123, 135)]),
              *channels(refs, queries, tracks, [slice(15, None), slice(0, 15)])]
    result = []
    for j, q in enumerate(queries):
        dt = np.array([r.time - q.time if r.session == q.session else np.inf for r in refs])
        # Do not let another view of the same dive identify its own query.
        eligible = np.abs(dt) > 2
        same_day = np.array([r.day == q.day for r in refs])
        same_camera = np.array([r.video == q.video for r in refs])
        local = np.abs(dt) <= 900
        gaps = []
        for indices in by_diver.values():
            times = np.sort(dt[indices])
            gaps.extend(np.diff(times[np.abs(times) <= 900]))
        period = np.median(gaps) if len(gaps) >= 3 else np.nan
        for diver, indices in by_diver.items():
            idx = np.array(indices)
            idx = idx[eligible[idx]]
            if not len(idx):
                continue
            distances = np.abs(dt[idx][local[idx]])
            nearest = distances.min() if len(distances) else np.nan
            timing = [nearest, nearest / period if period > 0 else np.nan,
                      np.sum(local[idx]), np.sum(same_day[idx]), len(idx)]
            evidence = []
            for table in tables:
                values = table[j, idx]
                for mask in (~same_day[idx], same_camera[idx]):
                    known = np.sort(values[mask & np.isfinite(values)])
                    evidence.extend([known[-1], known[-3:].mean(), known.mean()] if len(known)
                                    else [np.nan] * 3)
            if np.isfinite(evidence).any():
                result.append((q.id, diver, np.array(evidence + timing), len(idx)))
    return result


def fit(rows, truth, visual_only=False):
    x = np.nan_to_num(np.stack([r[2] for r in rows]), nan=-3.)
    y = np.array([truth[r[0]] == r[1] for r in rows])
    if len(set(y)) != 2:
        raise ValueError('Need matching and nonmatching pairs')
    model = HistGradientBoostingClassifier(max_iter=70, max_leaf_nodes=7, l2_regularization=3,
                                           min_samples_leaf=25, early_stopping=False, random_state=72)
    return model.fit(x[:, :-5] if visual_only else x, y)


@dataclass(frozen=True)
class Decision:
    diver: int
    score: float
    margin: float
    agrees: bool
    examples: int
    top_three: tuple[int, ...]


def decide(models, pairs):
    if not pairs:
        return {}
    x = np.nan_to_num(np.stack([row[2] for row in pairs]), nan=-3.)
    combined, visual = models
    scores = combined.predict_proba(x)[:, 1]
    appearance = visual.predict_proba(x[:, :-5])[:, 1]
    by_clip = defaultdict(list)
    for i, (clip, diver, _, count) in enumerate(pairs):
        by_clip[clip].append((float(scores[i]), float(appearance[i]), diver, count))
    results = {}
    for clip, ranks in by_clip.items():
        ranks.sort(reverse=True)
        score, look, diver, count = ranks[0]
        if len(ranks) < 2:
            continue
        agrees = look > max(r[1] for r in ranks[1:]) and look >= .5
        results[clip] = Decision(diver, score, score - ranks[1][0], agrees, count,
                                 tuple(row[2] for row in ranks[:3]))
    return results


def eligible(d, threshold):
    return bool(d and d.agrees and d.examples >= 3 and d.margin >= .35 and d.score >= threshold)


def calibrate(predictions, truth):
    # Count ties as one block. Never infer a safe cutoff from no decisions.
    viable = []
    for threshold in (.75, .8, .85, .9, .95, .975, .99):
        accepted = [(k, d) for k, d in predictions.items() if eligible(d, threshold)]
        if len(accepted) >= 20 and all(truth[k] == d.diver for k, d in accepted):
            viable.append(threshold)
    return min(viable, default=None)


def summary(clips, decisions, cutoff, groups):
    return virtual_diver.metrics(clips, decisions, groups,
                                 lambda d: cutoff is not None and eligible(d, cutoff))


def split_day(rows, day, seeds, *, strict):
    sessions = {c.session for c in rows if c.day == day}
    prior = [c for c in rows if c.day < day and c.session not in sessions and c.diver and c.status == 'kept'
             and (not strict or (c.reviewed and c.reviewed < day))]
    today = sorted((c for c in rows if c.day == day and c.status in ('kept', 'rejected')),
                   key=lambda c: (c.time, c.id))
    n = int(seeds * len(today))
    return prior + [c for c in today[:n] if c.diver], today[n:]


def atomic_private(path, payload):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as file:
        staging = Path(file.name)
        try:
            json.dump(payload, file, allow_nan=False)
            file.flush()
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)


def frequency_baseline(splits):
    first = top_three = total = 0
    for refs, targets in splits:
        popular = [d for d, _ in Counter(c.diver for c in refs).most_common(3)]
        for q in targets:
            if q.diver:
                total += 1
                first += q.diver in popular[:1]
                top_three += q.diver in popular
    return dict(kept=total, first_correct=first, top_three_correct=top_three)


def historical_search(rows, pending, tiles, previews):
    # For every new day, use only earlier human confirmations. A preview from
    # today must never replace a library descriptor in a later day's gallery.
    results = defaultdict(list)
    for day in sorted({c.day for c in pending if c.id in previews}):
        refs, _ = split_day(rows, day, 0, strict=True)
        queries = [c for c in pending if c.day == day and c.id in previews]
        source = tiles | {c.id: previews[c.id] for c in queries}
        _, ranked = virtual_diver.search(refs, queries, source, historical=True)
        for diver, items in ranked.items():
            results[diver].extend(items)
    return {k: sorted(v, reverse=True) for k, v in results.items()}


def run(rows, tiles, tracks, previews, output=None, holdout_days=3):
    days = sorted({c.day for c in rows if c.status == 'kept'})
    if holdout_days < 1 or len(days) < holdout_days + 5:
        raise ValueError('Need at least five development days plus held-out dates')
    test = days[-holdout_days:]
    # Simulate both a cold start and an operator already partway through review.
    # Older training examples were often backfilled later. Freeze development
    # at the first test date, including only confirmations available by then.
    test_sessions = {c.session for c in rows if c.day in test}
    dev = [c for c in rows if c.day < test[0] and c.session not in test_sessions
           and c.reviewed and c.reviewed < test[0]]
    # Backfills may leave whole dates empty as of the simulated review date.
    counts = Counter(c.day for c in dev if c.diver)
    usable = sorted(d for d in counts if counts[d] >= 10)
    if len(usable) < 5:
        raise ValueError('Insufficient reviewed history before holdout')
    train, calibration = usable[:-2], usable[-2:]
    truth = {c.id: c.diver for c in dev}
    training = []
    for day in train:
        for fraction in (0, .3, .6):
            refs, queries = split_day(dev, day, fraction, strict=False)
            training.extend(gallery(refs, queries, tiles, tracks))
    models = fit(training, truth), fit(training, truth, visual_only=True)
    held = []
    for day in calibration:
        refs, queries = split_day(dev, day, 0, strict=False)
        held.extend(gallery(refs, queries, tiles, tracks))
    threshold = calibrate(decide(models, held), truth)
    report = dict(train_days=len(train), calibration_days=len(calibration), test_days=len(test),
                  calibration_queries=len({r[0] for r in held}), cutoff=threshold, evaluation=[])
    splits = [split_day(rows, day, 0, strict=True) for day in test]
    report['frequency'] = frequency_baseline(splits)
    report['profiles'] = {
        name: virtual_diver.benchmark_splits(splits, vectors, historical=True)
        for name, vectors in [('tiles', tiles), ('tracks', tracks)]
    }
    for fraction in (0, .25, .5):
        cases, predictions, groups = [], {}, {}
        for day in test:
            refs, queries = split_day(rows, day, fraction, strict=True)
            cases.extend(queries)
            groups.update(virtual_diver.populations(refs, queries, tiles.keys() | tracks.keys()))
            predictions.update(decide(models, gallery(refs, queries, tiles, tracks)))
        report['evaluation'].append(dict(
            confirmed_fraction=fraction, shadow=summary(cases, predictions, .75, groups),
            calibrated=summary(cases, predictions, threshold, groups)))
    # An additional replay uses only descriptors produced from review previews.
    # Only the query changes. The gallery remains earlier confirmed library tiles.
    queries = [c for c in rows if c.id in previews and c.status == 'kept' and c.day in test]
    scores, groups = {}, {}
    preview_splits = []
    for day in test:
        refs, _ = split_day(rows, day, 0, strict=True)
        targets = [c for c in queries if c.day == day]
        preview_splits.append((refs, targets))
        source = tiles | {c.id: previews[c.id] for c in targets}
        groups.update(virtual_diver.populations(refs, targets, source))
        scores.update(decide(models, gallery(refs, targets, source, {})))
    report['preview_replay'] = summary(queries, scores, .75, groups)
    report['preview_profiles'] = virtual_diver.benchmark_splits(
        preview_splits, tiles, historical=True, query_vectors=previews)
    report['paired_tiles'] = virtual_diver.benchmark_splits(
        preview_splits, tiles, historical=True)

    # Offline search uses only human confirmations. Never recycle model
    # outputs as anchors, include no skipped clips, and never write the app DB.
    pending = [c for c in rows if c.status == 'pending' and not c.skipped and c.version['etag']]
    known = [r for r in rows if r.status == 'kept' and r.diver and r.reviewed]
    available = [q for q in pending if q.id in previews or q.id in tracks]
    sources = {c.id: tiles[c.id] for c in known if c.id in tiles} | {
        c.id: previews[c.id] for c in available if c.id in previews}
    decisions = decide(models, gallery(known, available, sources, tracks))
    # Profile search runs independently of the across-day estimator. Keep
    # each route's provenance and veto conflicting strong identifications.
    hits, searches = virtual_diver.review_recordings(known, available, tracks)
    # Across-day matches remain searchable, never sufficient for assignment.
    historical = historical_search(rows, pending, tiles, previews)
    groups = defaultdict(list)
    for c in available:
        d = decisions.get(c.id)
        local = hits.get(c.id)
        if not local or not local.accept:
            continue
        if eligible(d, .75) and d.diver != local.diver:
            continue
        groups[local.diver].append(dict(**c.version, score=local.score,
                                        margin=local.margin, examples=local.examples))
    assigned = {item['id'] for items in groups.values() for item in items}
    report['recording_replay'] = virtual_diver.benchmark(rows, tracks)
    report['pending'] = dict(total=len(pending), with_features=len(available),
                             pair_scored=len(decisions), local_scored=len(hits),
                             historical_profiles=len(historical),
                             historical_scored=len({k for items in historical.values() for _, k in items}),
                             grouped=len(assigned), grouped_profiles=len(groups), profiles=len(searches))
    if output:
        atomic_private(output, dict(
            version=1, mode='shadow', expires_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(),
            groups=groups, review=[c.version for c in pending if c.id not in assigned],
            searches=searches, historical_searches=historical))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rows', required=True, type=Path)
    parser.add_argument('--history', required=True, type=Path)
    parser.add_argument('--observations', type=Path)
    parser.add_argument('--previews', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--holdout-days', type=int, default=3)
    args = parser.parse_args()
    clips = load_rows(args.rows)
    with threadpool_limits(1):
        report = run(clips, read_tiles(args.history), read_tracks(args.observations, clips),
                     read_tiles(args.previews) if args.previews else {}, args.output, args.holdout_days)
    print(json.dumps(report, allow_nan=False, indent=2))


if __name__ == '__main__':
    main()
