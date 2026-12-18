from dataclasses import replace
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from automatic_review import Clip
from fusion_baseline import Centered
from pair_metric import fit


def synthetic(divers=12, sessions=8, per=6, seed=0, start=0):
    """Divers share a weak identity signal; recordings add a strong nuisance."""
    rng = np.random.default_rng(seed)
    identity = rng.normal(size=(divers, 519))
    rows, vectors = [], {}
    cid = start
    for s in range(sessions):
        nuisance = rng.normal(size=519) * 3
        present = rng.choice(divers, size=min(divers, 5), replace=False)
        for k in range(per * len(present)):
            d = int(present[k % len(present)])
            rows.append(Clip(cid, 100 + s, f'2026-01-{s+1:02d}', f's{s}', k * 30., 'kept', d,
                             f'2026-01-{s+1:02d}', {}))
            vectors[cid] = identity[d] * .6 + nuisance + rng.normal(size=519) * 1.5
            cid += 1
    return rows, vectors


def masked(rows):
    return [replace(c, diver=None, status='pending', reviewed='') for c in rows]


def auc(score, same):
    pos, neg = score[same], score[~same]
    order = np.argsort(np.r_[pos, neg])
    ranks = np.empty(len(order))
    ranks[order] = np.arange(1, len(order)+1)
    return (ranks[:len(pos)].sum() - len(pos)*(len(pos)+1)/2) / (len(pos)*len(neg))


def test_shape_nan_and_label_free_inference():
    rows, vectors = synthetic()
    model = fit(rows, vectors)
    test, tv = synthetic(seed=1, start=10_000)
    vectors = {**vectors, **tv}
    refs, queries = masked(test[:30]), masked(test[30:50])
    del vectors[refs[3].id], vectors[queries[5].id]
    out = model.similarity(refs, queries, vectors)
    assert out.shape == (20, 30) and out.dtype == float
    assert np.isnan(out[:, 3]).all() and np.isnan(out[5]).all()
    assert np.isfinite(np.delete(np.delete(out, 3, 1), 5, 0)).all()
    # Labels on refs/queries are never read.
    assert np.allclose(model.similarity(test[:30], test[30:50], vectors), out, equal_nan=True)


def test_ignores_unlabelled_and_rejected_rows_for_supervision():
    rows, vectors = synthetic()
    noisy = rows + [replace(c, id=c.id+50_000, status='rejected', diver=(c.diver+1) % 12) for c in rows[:40]]
    vectors.update({c.id+50_000: vectors[c.id] for c in rows[:40]})
    a = fit(rows, vectors)
    b = fit(noisy, vectors)
    assert b.coef is not None
    q = masked(rows[:20])
    # Rejected rows only shift the unsupervised scaler, never the labels.
    assert np.corrcoef(a.similarity(q, q, vectors).ravel(), b.similarity(q, q, vectors).ravel())[0, 1] > .9


def test_learned_metric_beats_centered_cosine_on_held_out_divers_sessions():
    rows, vectors = synthetic(divers=12, sessions=10)
    model = fit(rows, vectors)
    baseline = Centered(rows, vectors)
    # Same diver identities (seed 0), fresh recordings.
    test, tv = synthetic(divers=12, sessions=14, seed=0, start=20_000)
    test = test[len(rows):]
    vectors = {**vectors, **tv}
    q = masked(test)
    truth = np.array([c.diver for c in test])
    same = truth[:, None] == truth[None, :]
    off = ~np.eye(len(test), dtype=bool)
    learned = auc(model.similarity(q, q, vectors)[off], same[off])
    plain = auc(baseline.similarity(q, q, vectors)[off], same[off])
    assert learned > .75
    assert learned > plain + .05


def test_fallback_with_single_diver():
    rows, vectors = synthetic()
    one = [replace(c, diver=1) if c.diver == 1 else replace(c, diver=None, status='pending') for c in rows]
    model = fit(one, vectors)
    assert model.coef is None
    out = model.similarity(masked(rows[:5]), masked(rows[5:9]), vectors)
    assert out.shape == (4, 5) and np.isfinite(out).all()


def test_fit_and_200k_pair_inference_are_fast():
    rows, vectors = synthetic(divers=60, sessions=120, per=8, seed=3)
    assert len(rows) >= 4000
    t = time.perf_counter()
    model = fit(rows, vectors)
    assert time.perf_counter() - t < 30
    refs, queries = masked(rows[:500]), masked(rows[500:900])
    t = time.perf_counter()
    out = model.similarity(refs, queries, vectors)
    assert time.perf_counter() - t < 10
    assert out.shape == (400, 500) and np.isfinite(out).all()


def test_constant_frames_have_finite_scores():
    rows, vectors = synthetic(sessions=4, per=2)
    constant = {key: np.zeros(519) for key in vectors}
    model = fit(rows, constant)
    assert np.isfinite(model.similarity(rows[:4], masked(rows[4:]), constant)).all()
