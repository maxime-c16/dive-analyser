"""Private replay of interleaved human review, learned appearance and rotation."""
import argparse
from collections import defaultdict
from dataclasses import dataclass, replace
import json
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from threadpoolctl import threadpool_limits

from automatic_review import load_rows, read_tiles, split_day, atomic_private
from virtual_diver import metrics, rates


@dataclass(frozen=True)
class Result:
    diver: int
    top_three: tuple
    score: float
    margin: float
    supported: bool

    @property
    def accept(self):
        return self.supported and self.score >= .95 and self.margin >= .75


def hidden(clips):
    return [replace(c, diver=None, reviewed='', status='pending') for c in clips]


def prepare(model, cases, vectors, rotation=None):
    # Precompute label-free similarities once per batch. Only revealed
    # references will be accessible to any prediction.
    blind = hidden(cases)
    matrix = model.similarity(blind, blind, vectors)
    np.fill_diagonal(matrix, np.nan)
    if rotation is None:
        from rotation_metric import scores as rotation
    return {c.id: i for i, c in enumerate(cases)}, matrix, rotation


def session_profiles(refs, queries, cache):
    """Fit regularized one-vs-rest profiles on the current session's pair scores."""
    ids, matrix, _ = cache
    if not refs or not queries:
        return {}
    ref = np.array([ids[r.id] for r in refs])
    target = np.array([ids[q.id] for q in queries])
    # Treat a clip's similarity to each reference as a feature. Omit the
    # diagonal rather than encoding the true class via an exact self match.
    x = matrix[:, ref]
    observed = np.isfinite(x[ref])
    mean = np.where(observed, x[ref], 0).sum(0)/np.maximum(1, observed.sum(0))
    z = np.nan_to_num(x-mean)
    scale = np.sqrt(np.mean(z[ref]**2)) + 1e-6
    z = np.clip(z/scale, -4, 4)
    gram = z[ref].T @ z[ref]
    labels = np.array([r.diver for r in refs])
    people = np.unique(labels)
    y = (labels[:, None] == people).astype(float)
    y -= y.mean(0)
    weights = np.linalg.solve(gram + len(ref)*np.eye(len(ref)), z[ref].T @ y)
    predictions = z[target] @ weights
    return {(q.id, p): float(predictions[i, j]) for i, q in enumerate(queries)
            for j, p in enumerate(people)}


def features(refs, queries, cache, unknown=None):
    ids, matrix, scores = cache
    if {r.id for r in refs} & {q.id for q in queries}:
        raise ValueError('A query cannot be a training example')
    refs = [r for r in refs if r.diver and r.status == 'kept']
    by_person = defaultdict(list)
    for r in refs:
        by_person[r.diver].append(r)
    if unknown is None:
        rotation = scores(refs, hidden(queries))
    else:
        batch_unknown = {}
        rotation = scores(refs, hidden(queries), unknown=batch_unknown)
        unknown.update(batch_unknown)
    profile = session_profiles(refs, queries, cache)
    records = []
    for q in queries:
        # A synchronized second view of a confirmed event could leak the label
        # through both the profile projections and the timing distribution.
        if any(c.session == q.session and abs(c.time-q.time) <= 2 for c in refs):
            continue
        candidates = []
        for person, usable in by_person.items():
            values = matrix[ids[q.id], [ids[c.id] for c in usable]]
            values = np.sort(values[np.isfinite(values)])
            gaps = [c.time-q.time for c in usable]
            timing = rotation.get(q.id, {}).get(person, 0.)
            before = min((-t for t in gaps if t < 0), default=np.nan)
            after = min((t for t in gaps if t > 0), default=np.nan)
            candidates.append((person, [
                timing, len(usable), len(values), min(map(abs, gaps)), before, after,
                values[-1] if len(values) else np.nan,
                values[-3:].mean() if len(values) else np.nan,
                values.mean() if len(values) else np.nan,
                values[-2] if len(values) >= 2 else np.nan,
            ]))
        if not candidates:
            continue
        x = np.asarray([row for _, row in candidates], dtype=float)
        ranking = np.nan_to_num(x[:, [0, 7, 8]], nan=-1)
        recent = sorted(abs(q.time-r.time) for r in refs)
        tempo = np.median(recent[:6]) + 1e-6
        for i, (person, row) in enumerate(candidates):
            others = np.delete(ranking, i, 0)
            gap = ranking[i]-others.max(0) if len(others) else np.zeros(3)
            own = profile[q.id, person]
            other = max((profile[q.id, d] for d, _ in candidates if d != person), default=0.)
            # A diver rarely returns immediately. Normalize elapsed time to
            # local tempo, even on days with uneven gaps and long breaks.
            records.append((q.id, person, [*row, *gap, len(candidates), own, own-other,
                                            row[3]/tempo, row[1]/len(refs)]))
    return records


def predict(model, records, mode='fusion'):
    if not records:
        return {}
    x = np.array([r[2] for r in records])
    if mode == 'fusion':
        scores = model.predict_proba(x)[:, 1]
    elif mode == 'rotation':
        scores = x[:, 0]
    else:
        scores = x[:, 7]
    ranked = defaultdict(list)
    for (key, person, row), score in zip(records, scores):
        if np.isfinite(score):
            # Require both sources to favor this diver and at least three
            # independent visual observations for provisional sorting.
            support = mode == 'fusion' and row[2] >= 3 and row[10] > 0 and row[11] > 0
            ranked[key].append((float(score), person, support))
    results = {}
    for key, items in ranked.items():
        items.sort(reverse=True)
        if len(items) < 2:
            continue
        score, person, supported = items[0]
        results[key] = Result(person, tuple(r[1] for r in items[:3]), score, score-items[1][0], bool(supported))
    return results


def partition(cases, fraction, strategy, seed=0):
    count = int(len(cases)*fraction)
    if strategy == 'prefix':
        indices = range(count)
    elif strategy == 'spread':
        # Stratified jitter avoids sampling the same position in every cycle.
        rng = np.random.default_rng(seed)
        edges = np.linspace(0, len(cases), count+1, dtype=int)
        indices = [rng.integers(a, b) for a, b in zip(edges, edges[1:])]
    else:
        indices = np.random.default_rng(seed).permutation(len(cases))[:count]
    chosen = set(indices)
    return ([c for i, c in enumerate(cases) if i in chosen and c.diver],
            [c for i, c in enumerate(cases) if i not in chosen])


def train(batches):
    x, y = [], []
    for cases, cache in batches:
        truth = {c.id: c.diver for c in cases}
        for seed in range(8):
            for fraction in (.2, .35, .5, .65, .8):
                kind = 'prefix' if seed == 0 else 'spread' if seed % 2 else 'random'
                refs, queries = partition(cases, fraction, kind, seed)
                for key, person, row in features(refs, queries, cache):
                    x.append(row)
                    y.append(truth[key] == person)
    if len(set(y)) != 2:
        raise ValueError('Need positive and negative development examples')
    return HistGradientBoostingClassifier(max_iter=55, max_leaf_nodes=6, min_samples_leaf=50,
                                          l2_regularization=5, early_stopping=False,
                                          random_state=72).fit(x, y)


def review_uncertain(model, batch, cache, fraction, seed=72):
    """Simulate a reviewer resolving ambiguous clips in small batches."""
    refs, queries = partition(batch, min(.2, fraction), 'spread', seed)
    limit = len(batch) - int(len(batch)*fraction)
    while len(queries) > limit:
        hits = predict(model, features(refs, queries, cache))
        def priority(c, hits=hits):
            hit = hits.get(c.id)
            return (hit.score + hit.margin if hit else -1, c.time)
        count = min(max(1, len(batch)//10), len(queries)-limit)
        reveal = sorted(queries, key=priority)[:count]
        selected = {c.id for c in reveal}
        refs.extend(c for c in reveal if c.diver)
        queries = [q for q in queries if q.id not in selected]
    return refs, queries


def evaluate(model, batches, fraction, kind, vectors, seed=72, audit=None):
    from virtual_diver import populations
    from rotation_metric import scores, UNSEEN_TRANSITION
    cases, groups, records, withheld, trials = [], {}, [], [], {}
    risks, hidden_risks = {}, {}
    for batch, cache in batches:
        measure_unknown = cache[2] is scores
        if kind == 'active':
            refs, queries = review_uncertain(model, batch, cache, fraction, seed)
        else:
            refs, queries = partition(batch, fraction, kind, seed)
        records.extend(features(refs, queries, cache, risks if measure_unknown else None))
        cases.extend(queries)
        groups.update(populations(refs, queries, vectors))
        # Remove every label for one person from the current roster. Preserve
        # the positions of their now-unlabeled turns for the rotation model.
        for person in {c.diver for c in refs}:
            targets = [c for c in queries if c.diver == person]
            if not targets:
                continue
            rest = [r for r in refs if r.diver != person]
            blind = sorted(queries + [r for r in refs if r.diver == person], key=lambda c: c.time)
            trial_risks = {}
            pred = predict(model, features(rest, blind, cache, trial_risks if measure_unknown else None))
            hidden_risks.update({q.id: trial_risks[q.id] for q in targets if q.id in trial_risks})
            withheld.extend(targets)
            trials.update({q.id: pred[q.id] for q in targets if q.id in pred})
    report = {}
    for mode in ('rotation', 'appearance', 'fusion'):
        hits = predict(model, records, mode)
        report[mode] = metrics(cases, hits, groups, lambda hit: hit.accept)
    # Diagnostics only. The thresholds are never chosen from test labels.
    report['diagnostics'] = []
    for threshold in (.5, .7, .85, .95):
        def passes(hit, cutoff=threshold):
            return hit.supported and hit.score >= cutoff
        selected = [q for q in cases if q.id in hits and passes(hits[q.id])]
        if audit is not None and threshold == .85:
            audit['selected'].update(q.id for q in selected)
            audit['wrong'].update(q.id for q in selected if q.diver != hits[q.id].diver)
            audit['absent'].update(k for k, hit in trials.items() if passes(hit))
        report['diagnostics'].append(dict(
            threshold=threshold, assigned=len(selected),
            correct=sum(q.diver == hits[q.id].diver for q in selected),
            absent_assigned=sum(passes(hit) for hit in trials.values())))
    # Test the unseen-state veto against the existing 0.85 diagnostic.
    # Require less evidence for an unknown diver than the transition prior.
    if risks:
        def survives(key, hit, risk):
            return hit.supported and hit.score >= .85 and risk.get(key, 1.) < UNSEEN_TRANSITION
        selected = [q for q in cases if q.id in hits and survives(q.id, hits[q.id], risks)]
        report['veto'] = dict(assigned=len(selected),
                              correct=sum(q.diver == hits[q.id].diver for q in selected),
                              absent_assigned=sum(survives(k, h, hidden_risks) for k, h in trials.items()))
    report['absent_from_roster'] = rates(withheld, trials, {k for k, v in trials.items() if v.accept})
    return report


def sessions(rows):
    by_session = defaultdict(list)
    for c in rows:
        by_session[c.session].append(c)
    return [sorted(batch, key=lambda c: (c.time, c.id)) for batch in by_session.values()]


def cold_search(model, rows, days, vectors, previews=None):
    """Rank profiles from older dates without access to today's confirmations."""
    total = first = three = scored = unseen = 0
    for day in days:
        refs, queries = split_day(rows, day, 0, strict=True)
        queries = [q for q in queries if q.diver and (previews is None or q.id in previews)]
        if not queries:
            continue
        source = {r.id: vectors[r.id] for r in refs if r.id in vectors}
        query_vectors = vectors if previews is None else previews
        source.update({q.id: query_vectors[q.id] for q in queries if q.id in query_vectors})
        scores = model.similarity(refs, hidden(queries), source)
        labels = np.asarray([c.diver for c in refs])
        for q, row in zip(queries, scores):
            total += 1
            unseen += int(q.diver not in labels)
            ranked = []
            for person in np.unique(labels):
                values = np.sort(row[(labels == person) & np.isfinite(row)])
                if len(values):
                    ranked.append((values[-3:].mean(), int(person)))
            order = [p for _, p in sorted(ranked, reverse=True)]
            scored += bool(order)
            first += q.diver in order[:1]
            three += q.diver in order[:3]
    return dict(total=total, scored=scored, first=first, top_three=three, unseen=unseen)


def run(rows, vectors, previews, output=None, baseline=False, repeats=1):
    if baseline:
        import fusion_baseline as pair_metric
        from fusion_baseline import scores
    else:
        import pair_metric
        from rotation_metric import scores
    days = sorted({c.day for c in rows if c.diver})
    test = days[-3:]
    excluded = {c.session for c in rows if c.day in test}
    dev = [c for c in rows if c.session not in excluded and c.day < test[0] and c.reviewed
           and c.reviewed < test[0] and c.status in ('kept', 'rejected')]
    usable = [d for d in days if sum(c.day == d and bool(c.diver) for c in dev) >= 10]
    if len(usable) < 5:
        raise ValueError('Insufficient development days')
    boundary = usable[-2]
    validation = [c for c in dev if c.day >= boundary]
    reserved = {c.session for c in validation}
    training = [c for c in dev if c.day < boundary and c.session not in reserved and c.diver]
    metric = pair_metric.fit(training, {c.id: vectors[c.id] for c in training if c.id in vectors})

    def batches(clips, source):
        return [(batch, prepare(metric, batch, source, scores)) for batch in sessions(clips)]

    model = train(batches(validation, vectors))
    targets = [q for day in test for q in split_day(rows, day, 0, strict=True)[1]]
    test_batches = batches(targets, vectors)
    report = dict(pair_train=len(training), fusion_train=len(validation), test=len(targets))
    report['cold'] = cold_search(metric, rows, test, vectors)
    report['cold_preview'] = cold_search(metric, rows, test, vectors, previews)
    audits = {f: defaultdict(set) for f in (.5, .8)}
    for strategy, fraction in [('prefix', .5), ('spread', .2), ('spread', .5), ('spread', .8),
                               ('active', .5), ('active', .8)]:
        report[f'{strategy}_{fraction}'] = evaluate(
            model, test_batches, fraction, strategy, vectors,
            audit=audits[fraction] if strategy == 'active' else None)
    paired = [q for q in targets if q.id in previews and q.diver]
    report['preview'] = evaluate(model, batches(paired, previews), .5, 'prefix', previews)
    if repeats > 1:
        # Repeated masks measure sensitivity to the first review batch.
        # These are not new independent sessions.
        report['sensitivity'] = {}
        for fraction in (.5, .8):
            trials = [report[f'active_{fraction}']]
            for seed in range(73, 72+repeats):
                trials.append(evaluate(model, test_batches, fraction, 'active', vectors, seed, audits[fraction]))
            report['sensitivity'][str(fraction)] = [
                dict(kept=t['fusion']['kept'], first=t['fusion']['first_correct'],
                     three=t['fusion']['top_three_correct'], assigned=t['fusion']['assigned'],
                     correct=t['fusion']['correct'], veto=t.get('veto'), alternate=t['diagnostics'][2],
                     absent=t['absent_from_roster']['scored']) for t in trials]
    report['distinct_diagnostic'] = {
        str(f): {key: len(ids) for key, ids in audit.items()} for f, audit in audits.items()}
    if output:
        pending = [q for q in rows if q.status == 'pending' and not q.skipped and q.version['etag']]
        queue = []
        for batch in sessions(pending):
            refs = [c for c in rows if c.session == batch[0].session and c.diver and c.reviewed]
            source = {c.id: vectors[c.id] for c in refs if c.id in vectors}
            source.update({c.id: previews[c.id] for c in batch if c.id in previews})
            cache = prepare(metric, refs+batch, source, scores)
            hits = predict(model, features(refs, batch, cache))
            for q in batch:
                hit = hits.get(q.id)
                queue.append(dict(version=q.version, ranking=hit.top_three if hit else (),
                                  provisional=bool(hit and hit.accept)))
        atomic_private(output, dict(mode='human-review', candidates=queue))
        report['queue'] = dict(total=len(queue), provisional=sum(c['provisional'] for c in queue))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('rows', 'history', 'previews', 'output'):
        parser.add_argument('--'+key, type=Path, required=key != 'output')
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--baseline', action='store_true')
    args = parser.parse_args()
    with threadpool_limits(1):
        print(json.dumps(run(load_rows(args.rows), read_tiles(args.history), read_tiles(args.previews),
                             args.output, args.baseline, args.repeats), allow_nan=False, indent=2))
