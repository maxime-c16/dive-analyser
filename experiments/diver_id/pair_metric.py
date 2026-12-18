"""Supervised pair similarity for DiverID strobe descriptors.

``fit(rows, vectors)`` learns from earlier development clips only: rows whose
status is ``kept`` with a solo diver label and a strobe vector (519 values, see
profile_tiles.py: 15 LAB percentiles, 108 HSV histogram, 12 box statistics,
384 DINOv2). The returned model scores pairs with ``similarity(refs, queries,
vectors)`` and never reads the ``diver`` or ``status`` of refs or queries.

Model:
1. Robust per-dimension standardisation (block-aware std floor, clipped).
2. Equal-energy blocks, PCA, then shrinkage LDA over diver labels so that
   directions that vary inside one diver (lighting, camera, pool) are muted.
3. A logistic pair model over the LDA cosine, per-block cosines and whether
   both clips share a recording or video. Its pair examples are cross-fitted
   by recording so the LDA never scores pairs it was trained on; positives and
   negatives are drawn both within and across recordings.
"""
from __future__ import annotations

import numpy as np

_BLOCKS_519 = ((0, 15), (15, 123), (123, 135), (135, 519))
_CLIP = 4.0
_PCA_MAX = 128
_LDA_MAX = 48
_SHRINK = 0.15
_PAIRS_PER_KIND = 40_000


def _blocks(dim):
    return _BLOCKS_519 if dim == 519 else ((0, dim),)


def _normalise(x):
    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)


class _Scaler:
    def __init__(self, x):
        self.blocks = _blocks(x.shape[1])
        self.mean = x.mean(axis=0)
        std = x.std(axis=0)
        for a, b in self.blocks:
            std[a:b] = np.maximum(std[a:b], std[a:b].mean() * .25 + 1e-6)
        self.std = std

    def __call__(self, x):
        return np.clip((x - self.mean) / self.std, -_CLIP, _CLIP)

    def block_units(self, z):
        return [_normalise(z[:, a:b]) for a, b in self.blocks]

    def balanced(self, z):
        return np.concatenate([z[:, a:b] / np.sqrt(b - a) for a, b in self.blocks], axis=1)


class _Projection:
    """PCA followed by shrinkage LDA, ending in unit vectors."""

    def __init__(self, x, labels):
        self.mean = x.mean(axis=0)
        centred = x - self.mean
        k = max(1, min(_PCA_MAX, len(x) - 1, x.shape[1]))
        _, _, vt = np.linalg.svd(centred, full_matrices=False)
        self.pca = vt[:k].T
        p = centred @ self.pca
        classes, inverse = np.unique(labels, return_inverse=True)
        means = np.zeros((len(classes), p.shape[1]))
        np.add.at(means, inverse, p)
        counts = np.bincount(inverse, minlength=len(classes)).astype(float)
        means /= counts[:, None]
        within = p - means[inverse]
        sw = within.T @ within / max(1, len(p) - len(classes))
        sw = (1 - _SHRINK) * sw + _SHRINK * np.trace(sw) / len(sw) * np.eye(len(sw))
        centre = p.mean(axis=0)
        between = (means - centre) * np.sqrt(counts)[:, None]
        sb = between.T @ between / len(p)
        # Solve the generalised problem through a Cholesky whitening.
        # Repeated or constant thumbnails can have zero within-class scatter.
        chol = np.linalg.cholesky(sw + 1e-9 * np.eye(len(sw)))
        inv = np.linalg.inv(chol)
        values, vectors = np.linalg.eigh(inv @ sb @ inv.T)
        order = np.argsort(values)[::-1][:max(1, min(_LDA_MAX, len(classes) - 1))]
        values = np.maximum(values[order], 0)
        weights = np.sqrt(values / (1 + values)) + 1e-6
        self.lda = self.pca @ (inv.T @ vectors[:, order]) * weights

    def __call__(self, x):
        return _normalise((x - self.mean) @ self.lda)


def _pair_features(proj, units, same_session, same_video):
    """Feature stack for flat index pairs. ``proj``/``units`` are (a, b) tuples."""
    lda = np.einsum('ij,ij->i', proj[0], proj[1])
    cols = [lda] + [np.einsum('ij,ij->i', u, v) for u, v in zip(units[0], units[1])]
    s = same_session.astype(float)
    v = same_video.astype(float)
    return np.column_stack(cols + [s, v] + [c * s for c in cols])


def _sample_pairs(index, labels, sessions, rng):
    """Positive and negative pairs, within and across recordings."""
    n = len(index)
    if n < 2:
        return np.empty((0, 2), int)
    out = []
    pairs = rng.integers(0, n, size=(_PAIRS_PER_KIND, 2))
    out.append(pairs)
    by_session = {}
    for k, i in enumerate(index):
        by_session.setdefault(sessions[i], []).append(k)
    by_label = {}
    for k, i in enumerate(index):
        by_label.setdefault(labels[i], []).append(k)
    for groups in (by_session, by_label):
        members = [np.array(g) for g in groups.values() if len(g) > 1]
        if not members:
            continue
        sizes = np.array([len(g) ** 2 for g in members], float)
        pick = rng.choice(len(members), size=_PAIRS_PER_KIND, p=sizes / sizes.sum())
        a = np.empty(_PAIRS_PER_KIND, int)
        b = np.empty(_PAIRS_PER_KIND, int)
        for g in np.unique(pick):
            sel = pick == g
            a[sel] = rng.choice(members[g], sel.sum())
            b[sel] = rng.choice(members[g], sel.sum())
        out.append(np.column_stack((a, b)))
    pairs = np.concatenate(out)
    pairs = pairs[pairs[:, 0] != pairs[:, 1]]
    return np.unique(np.sort(pairs, axis=1), axis=0)


def _folds(sessions, rng, k=3):
    unique = np.array(sorted(set(sessions)))
    if len(unique) >= k:
        perm = rng.permutation(len(unique))
        group = {s: perm[i] % k for i, s in enumerate(unique)}
        assign = np.array([group[s] for s in sessions])
    else:
        assign = rng.integers(0, k, size=len(sessions))
    return [np.flatnonzero(assign == f) for f in range(k)]


def _logistic(x, y, iters=300, l2=1e-2):
    """Class-balanced L2 logistic regression by Newton steps."""
    mu, sd = x.mean(axis=0), x.std(axis=0) + 1e-9
    z = np.column_stack(((x - mu) / sd, np.ones(len(x))))
    pos = max(1, y.sum())
    neg = max(1, len(y) - y.sum())
    w_sample = np.where(y == 1, len(y) / (2 * pos), len(y) / (2 * neg))
    w = np.zeros(z.shape[1])
    reg = np.full(z.shape[1], l2)
    reg[-1] = 0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(z @ w, -30, 30)))
        grad = z.T @ (w_sample * (p - y)) / len(y) + reg * w
        hess = (z * (w_sample * p * (1 - p))[:, None]).T @ z / len(y) + np.diag(reg + 1e-9)
        step = np.linalg.solve(hess, grad)
        w -= step
        if np.abs(step).max() < 1e-7:
            break
    coef = w[:-1] / sd
    return coef, w[-1] - coef @ mu


class PairMetric:
    def __init__(self, rows, vectors, seed=0):
        rng = np.random.default_rng(seed)
        known = [c for c in rows if c.id in vectors]
        if not known:
            raise ValueError('No development clips with vectors')
        x_all = np.stack([np.asarray(vectors[c.id], float) for c in known])
        self.scaler = _Scaler(x_all)
        self.dim = x_all.shape[1]
        labelled = [c for c in known if c.status == 'kept' and c.diver is not None]
        labels = np.array([c.diver for c in labelled])
        self.projection = None
        self.coef = None
        if len(labelled) < 8 or len(set(labels.tolist())) < 2:
            return
        z = self.scaler(np.stack([np.asarray(vectors[c.id], float) for c in labelled]))
        balanced = self.scaler.balanced(z)
        units = self.scaler.block_units(z)
        sessions = np.array([str(c.session) for c in labelled])
        videos = np.array([c.video for c in labelled])
        feats, ys = [], []
        for held in _folds(sessions, rng):
            train = np.setdiff1d(np.arange(len(labelled)), held)
            if len(held) < 2 or len(set(labels[train].tolist())) < 2:
                continue
            proj = _Projection(balanced[train], labels[train])(balanced[held])
            pairs = _sample_pairs(held, labels, sessions, rng)
            if not len(pairs):
                continue
            a, b = held[pairs[:, 0]], held[pairs[:, 1]]
            pa, pb = proj[pairs[:, 0]], proj[pairs[:, 1]]
            feats.append(_pair_features((pa, pb), ([u[a] for u in units], [u[b] for u in units]),
                                        sessions[a] == sessions[b], videos[a] == videos[b]))
            ys.append((labels[a] == labels[b]).astype(float))
        if not feats:
            return
        y = np.concatenate(ys)
        if y.min() == y.max():
            return
        self.coef, self.bias = _logistic(np.concatenate(feats), y)
        self.projection = _Projection(balanced, labels)

    def _embed(self, clips, vectors):
        idx = [k for k, c in enumerate(clips) if c.id in vectors]
        if not idx:
            return idx, None, None
        x = np.stack([np.asarray(vectors[clips[k].id], float) for k in idx])
        if x.shape[1] != self.dim:
            raise ValueError(f'Expected {self.dim} values per vector, got {x.shape[1]}')
        z = self.scaler(x)
        proj = self.projection(self.scaler.balanced(z)) if self.projection else None
        return idx, proj, self.scaler.block_units(z)

    def similarity(self, refs, queries, vectors):
        refs, queries = list(refs), list(queries)
        result = np.full((len(queries), len(refs)), np.nan)
        qi, qp, qu = self._embed(queries, vectors)
        ri, rp, ru = self._embed(refs, vectors)
        if not qi or not ri:
            return result
        cols = [qu_b @ ru_b.T for qu_b, ru_b in zip(qu, ru)]
        if self.coef is None:
            result[np.ix_(qi, ri)] = np.mean(cols, axis=0)
            return result
        cols.insert(0, qp @ rp.T)
        same_s = (np.array([str(queries[k].session) for k in qi])[:, None]
                  == np.array([str(refs[k].session) for k in ri])[None, :]).astype(float)
        same_v = (np.array([queries[k].video for k in qi])[:, None]
                  == np.array([refs[k].video for k in ri])[None, :]).astype(float)
        stack = cols + [same_s, same_v] + [c * same_s for c in cols]
        score = np.full(cols[0].shape, self.bias)
        for weight, mat in zip(self.coef, stack):
            score += weight * mat
        result[np.ix_(qi, ri)] = score
        return result


fit = PairMetric
