"""Fit competing visual profiles on confirmed tracks and search a whole recording."""
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.preprocessing import StandardScaler


@dataclass(frozen=True)
class Hit:
    diver: int
    score: float
    margin: float
    examples: int
    neighbors: int
    likeness: float
    separation: float
    stability: float
    top_three: tuple[int, ...]

    @property
    def accept(self):
        # A vote here only moves a local copy into a provisional review folder.
        return (self.examples >= 3 and self.score >= .60 and self.margin >= .35
                and self.neighbors >= 2 and self.likeness > .15 and self.separation > 0
                and self.stability >= .8)


def fit_profiles(x, y, queries):
    # The same clip is evidence for its diver and a counterexample for every
    # other profile. Fit one binary classifier per diver so all can say no.
    scaler = StandardScaler().fit(x)
    observed = scaler.var_ > 1e-8
    if not observed.any():
        return None
    samples, targets = [np.clip(scaler.transform(z)[:, observed], -3, 3) for z in (x, queries)]
    identities = np.unique(y)
    scores = []
    for identity in identities:
        model = LogisticRegression(C=.06, class_weight='balanced', max_iter=300)
        model.fit(samples, y == identity)
        scores.append(model.predict_proba(targets)[:, 1])
    return identities, np.stack(scores, axis=1), cosine_similarity(targets, samples)


def search(references, candidates, tracks, *, historical=False):
    """Return one winner per clip plus each profile's ranked search results.

    Local profiles require one recording. In historical mode every reference
    must predate the queries, including its confirmation.
    """
    refs = [c for c in references if c.id in tracks and c.diver and c.status == 'kept']
    queries = [c for c in candidates if c.id in tracks]
    # A two-way classifier on a sparse gallery tends to assign every new
    # participant to one of the two known people. Require diverse negatives.
    if not queries or len(refs) < 6 or len({c.diver for c in refs}) < 3:
        return {}, {}
    if historical:
        day = min(c.day for c in queries)
        sessions = {c.session for c in queries}
        if any(c.day >= day or not c.reviewed or c.reviewed >= day or c.session in sessions
               for c in refs):
            raise ValueError('Historical references must be confirmed before the test session')
    elif len({c.video for c in refs + queries}) != 1:
        raise ValueError('Mixing cameras in a recording profile')
    if {r.id for r in refs} & {q.id for q in queries}:
        raise ValueError('A target cannot train its own profile')
    refs.sort(key=lambda c: (c.time, c.id))
    x, z = (np.stack([tracks[c.id] for c in clips]) for clips in (refs, queries))
    y = np.array([c.diver for c in refs])
    fit = fit_profiles(x, y, z)
    if fit is None:
        return {}, {}
    identities, scores, sim = fit
    # Test the winning profile after dropping different subsets of the
    # reference set. The scaler is also refitted on each subset.
    wins = identities[scores.argmax(axis=1)]
    unchanged = np.zeros(len(queries))
    for fold in range(5):
        keep = np.arange(len(y)) % 5 != fold
        if len(set(y[keep])) < 2:
            continue
        partial = fit_profiles(x[keep], y[keep], z)
        if partial is not None:
            labels, partial_scores, _ = partial
            unchanged += labels[partial_scores.argmax(axis=1)] == wins
    hits = {}
    ranked = defaultdict(list)
    counts = Counter(y)
    for i, query in enumerate(queries):
        if any(abs(c.time - query.time) <= 2 for c in refs):
            continue
        order = scores[i].argsort()[::-1]
        for j in order:
            ranked[int(identities[j])].append((float(scores[i, j]), query.id))
        winner = int(identities[order[0]])
        same = y == winner
        best = float(sim[i, same].max())
        first, second = scores[i, order[:2]]
        hits[query.id] = Hit(winner, float(first), float(first-second), counts[winner],
                             int(sum(same[sim[i].argsort()[-3:]])), best,
                             best-float(sim[i, ~same].max()), float(unchanged[i]/5),
                             tuple(int(identities[j]) for j in order[:3]))
    return hits, {key: sorted(items, reverse=True) for key, items in ranked.items()}


def review_recordings(known, pending, tracks):
    winners = {}
    results = defaultdict(list)
    for video in sorted({c.video for c in pending if c.id in tracks}):
        refs = [c for c in known if c.video == video]
        targets = [c for c in pending if c.video == video]
        hits, ranked = search(refs, targets, tracks)
        winners.update(hits)
        for diver, items in ranked.items():
            results[diver].extend(items)
    return winners, {k: sorted(v, reverse=True) for k, v in results.items()}


def populations(refs, queries, vectors):
    """Classify evaluation cases after inference, without dropping failures."""
    known = {c.diver for c in refs if c.diver}
    supported = {c.diver for c in refs if c.diver and c.id in vectors}
    result = {}
    for c in queries:
        if c.status == 'rejected':
            group = 'rejected'
        elif not c.diver:
            raise ValueError('Missing evaluation label')
        elif c.diver not in known:
            group = 'unseen'
        elif c.diver not in supported:
            group = 'no_reference_features'
        else:
            group = 'represented'
        result[c.id] = group
    return result


def rates(cases, hits, chosen):
    scored = sum(c.id in hits for c in cases)
    assigned = sum(c.id in chosen for c in cases)
    return dict(total=len(cases), scored=scored, assigned=assigned,
                assigned_rate=assigned/len(cases) if cases else None,
                assigned_given_score=assigned/scored if scored else None)


def metrics(cases, hits, groups, accept):
    kept = [c for c in cases if c.diver]
    chosen = {c.id for c in cases if c.id in hits and accept(hits[c.id])}
    correct = sum(hits[c.id].diver == c.diver for c in kept if c.id in chosen)
    result = rates(cases, hits, chosen)
    result.update(kept=len(kept), correct=correct, wrong=len(chosen)-correct,
                  first_correct=sum(hits[c.id].diver == c.diver for c in kept if c.id in hits),
                  top_three_correct=sum(c.diver in hits[c.id].top_three for c in kept if c.id in hits),
                  precision=correct/len(chosen) if chosen else None,
                  recall=correct/len(kept) if kept else None)
    for name in ('unseen', 'no_reference_features', 'rejected', 'represented'):
        subset = [c for c in cases if groups[c.id] == name]
        result[name] = rates(subset, hits, chosen)
        result[name]['divers'] = len({c.diver for c in subset if c.diver})
    return result


def measure_search(counts, refs, queries, ranked, hits):
    """Ask the reverse question. For each profile, find its dives in this batch."""
    truth = {q.id: q.diver for q in queries}
    present = {d for d in truth.values() if d}
    accepted = {hit.diver for hit in hits.values() if hit.accept}
    known = {c.diver for c in refs if c.diver}
    counts['new_divers'] += len(present - known)
    for diver in known:
        if diver not in present:
            counts['absent'] += 1
            counts['absent_assigned'] += int(diver in accepted)
            continue
        counts['present'] += 1
        items = ranked.get(diver, [])
        counts['ranked'] += bool(items)
        counts['first'] += any(truth[key] == diver for _, key in items[:1])
        counts['top_three'] += any(truth[key] == diver for _, key in items[:3])


def benchmark_splits(splits, vectors, *, historical=False, query_vectors=None):
    """Evaluate natural absences and a separate, forced unknown-person test."""
    test, withheld = [], []
    counts = Counter(dict.fromkeys(('present', 'absent', 'absent_assigned', 'new_divers',
                                    'ranked', 'first', 'top_three'), 0))
    hits, groups, unknown_hits = {}, {}, {}
    if query_vectors is None:
        query_vectors = vectors
    for refs, queries in splits:
        if not queries:
            continue
        source = {r.id: vectors[r.id] for r in refs if r.id in vectors}
        source.update({q.id: query_vectors[q.id] for q in queries if q.id in query_vectors})
        found, ranked = search(refs, queries, source, historical=historical)
        measure_search(counts, refs, queries, ranked, found)
        hits.update(found)
        test.extend(queries)
        cohort = populations(refs, queries, vectors)
        groups.update(cohort)
        # Each originally represented diver is removed from this entire fit,
        # including normalization, negatives, nearest neighbors and stability.
        by_diver = defaultdict(list)
        for q in queries:
            if cohort[q.id] == 'represented':
                by_diver[q.diver].append(q)
        for diver, targets in by_diver.items():
            rest = [r for r in refs if r.diver != diver]
            withheld.extend(targets)
            found, _ = search(rest, targets, source, historical=historical)
            unknown_hits.update(found)
    if len(groups) != len(test):
        raise ValueError('Overlapping test queries')
    result = metrics(test, hits, groups, lambda hit: hit.accept)
    result['search'] = dict(counts)
    result['with_features'] = sum(c.id in query_vectors for c in test)
    wrong = {key for key, hit in unknown_hits.items() if hit.accept}
    result['withheld'] = rates(withheld, unknown_hits, wrong)
    result['withheld']['divers'] = len({c.diver for c in withheld})
    return result


def benchmark(rows, tracks):
    results = []
    videos = sorted({c.video for c in rows if c.id in tracks and c.diver})
    for fraction in (.25, .50, .75):
        splits = []
        for video in videos:
            cases = sorted((c for c in rows if c.video == video and c.status in ('kept', 'rejected')),
                           key=lambda c: (c.time, c.id))
            n = int(fraction * len(cases))
            splits.append((cases[:n], cases[n:]))
        results.append(dict(fraction=fraction, recordings=len(videos),
                            **benchmark_splits(splits, tracks)))
    return results
