"""Reference models for the same masked replay as the learned pair and rotation models."""
from collections import Counter
import numpy as np
from sklearn.metrics.pairwise import cosine_similarity


class Centered:
    def __init__(self, rows, vectors):
        x = np.stack([vectors[c.id] for c in rows if c.id in vectors])
        self.mean = x.mean(axis=0)
        self.std = x.std(axis=0)

    def similarity(self, refs, queries, vectors):
        result = np.full((len(queries), len(refs)), np.nan)
        i = [k for k, c in enumerate(queries) if c.id in vectors]
        j = [k for k, c in enumerate(refs) if c.id in vectors]
        if not i or not j:
            return result
        data = np.stack([vectors[queries[k].id] for k in i]+[vectors[refs[k].id] for k in j])
        similarities = []
        for b in (slice(0, 15), slice(15, 123), slice(135, None)):
            scale = np.maximum(self.std[b], self.std[b].mean()*.25 + 1e-6)
            values = np.clip((data[:, b]-self.mean[b])/scale, -4, 4)
            similarities.append(cosine_similarity(values[:len(i)], values[len(i):]))
        result[np.ix_(i, j)] = np.mean(similarities, axis=0)
        return result


def scores(refs, queries):
    # Tally the labels that occurred a whole number of turns away.
    people = Counter(c.diver for c in refs)
    if not people:
        return {}
    order = sorted(refs+queries, key=lambda c: (c.time, c.id))
    pos = {c.id: i for i, c in enumerate(order)}
    distance = Counter()
    for c in refs:
        for r in refs:
            delta = pos[c.id]-pos[r.id]
            if 2 <= delta <= 12 and r.diver == c.diver:
                distance[delta] += 1
    period = max(range(2, 13), key=lambda k: distance[k] - .5*abs(k-len(people)))
    out = {}
    for q in queries:
        weights = {p: .2 for p in people}
        for c in refs:
            delta = abs(pos[c.id]-pos[q.id])
            if delta % period == 0:
                weights[c.diver] += period/delta
        total = sum(weights.values())
        out[q.id] = {p: v/total for p, v in weights.items()}
    return out


fit = Centered
