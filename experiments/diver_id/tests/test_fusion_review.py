from dataclasses import replace
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from automatic_review import Clip
from fusion_review import features, hidden, partition, predict, prepare, review_uncertain


def batch():
    return [Clip(i, 1, '2026-01-01', 's', i*17., 'kept', 1+i%4, '2026-01-01', {})
            for i in range(40)]


class FakeMetric:
    def similarity(self, refs, queries, vectors):
        assert all(c.diver is None and not c.reviewed and c.status == 'pending' for c in refs+queries)
        return np.array([[float(r.id % 4 == q.id % 4) for r in refs] for q in queries])


class FakeClassifier:
    def predict_proba(self, x):
        return np.stack((1-x[:, 7], x[:, 7]), axis=1)


def test_hidden_query_never_used_for_rotation_or_appearance():
    cases = batch()
    cache = prepare(FakeMetric(), cases, {})
    refs, queries = partition(cases, .5, 'spread', 72)
    a = features(refs, queries, cache)
    b = features(refs, hidden(queries), cache)
    assert a
    np.testing.assert_allclose([r[2] for r in a], [r[2] for r in b])
    with pytest.raises(ValueError):
        features(refs, refs, cache)


def test_active_budget_and_missing_features():
    cases = batch()
    cases[0] = replace(cases[0], status='rejected', diver=None)
    cache = prepare(FakeMetric(), cases, {})
    refs, queries = review_uncertain(FakeClassifier(), cases, cache, .5)
    assert len(queries) == 20
    assert all(r.diver for r in refs)
    assert not {c.id for c in refs} & {c.id for c in queries}
    cache[1][:] = np.nan
    assert not predict(None, features(refs, queries, cache), 'appearance')


def test_conflicting_rotation_blocks_assignment():
    rows = [(1, 3, [.2, 4, 4, 15, 15, 15, 1, .99, .9, .8, -.3, .8, .8, 2]),
            (1, 4, [.8, 4, 4, 15, 15, 15, .1, .01, .1, .1, .3, -.8, -.8, 2])]
    result = predict(FakeClassifier(), rows)[1]
    assert result.diver == 3 and not result.accept


def test_near_simultaneous_reference_abstains_even_if_other_candidates_exist():
    rows = batch()
    query = replace(rows[-1], time=rows[0].time+1, video=2)
    cache = prepare(FakeMetric(), rows[:-1]+[query], {})
    assert features(rows[:-1], [query], cache) == []
