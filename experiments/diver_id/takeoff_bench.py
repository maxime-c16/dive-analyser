"""Offline benchmark for take-off crop embeddings in one training session.

Each embedding archive holds one or more L2-normalised crops of the diver
standing on the board before take-off: ``ids`` (clip id per row, several rows
per clip in time order), ``k`` (crop index), ``x`` (float32, N x d) and an
optional crop quality ``q``. A clip absent from an archive stays in every
denominator and counts as wrong.

The last three dates with confirmed dives are TEST. Everything earlier is DEV,
evaluated leave-one-date-out. Every learned transform, fusion weight,
calibrator, clustering cut and decision threshold is fitted on DEV only; DEV
numbers are out-of-fold. A query's own label is never read by a scorer, and a
clip within two seconds of a confirmation in the same session is a duplicate
and is not scored.

Protocols (stdout carries aggregates only; ``--output`` writes private
per-clip TEST predictions):

A. k-shot: the first k confirmed dives of every diver in the session.
B. Chronological 20/50/80% reveal, plus random masks (``--seeds``).
C. Label-free agglomerative clustering per session: purity, ARI and taps.
D. Selective auto-assignment from a calibrated probability.
E. Open set: each diver's confirmations hidden in turn, and rejected clips.
F. ``--rotation`` fuses ``rotation_metric.scores`` log-linearly.
G. History gallery (``--history``): references are every confirmed clip of
   earlier dates, with no confirmation on the query day (``g0``), or plus the
   first k same-day confirmations per diver (``g1``..``g3``). Divers without
   history count as wrong in top-k and as open-set trials; ``hidden-g0``
   hides each present diver's history in turn. Calibration and thresholds are
   fitted on DEV G episodes only.

Options: ``--pool anchor`` keeps the crops that resemble the two crops closest
to take-off; ``--side INDEX..`` fuses board position and apparent height from
the crop index with same-session references (weight fitted on DEV). A noise
ceiling diagnostic reports how many TEST errors are clips that look less like
every other clip of their labelled diver that day than a typical clip looks
like its nearest stranger (a likely wrong subject rather than a recognition
miss). An archive ``name.npz`` may come with ``name.folds/<date>.npz``: a
model trained without that DEV date, used for that DEV fold only.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
import fnmatch
import json
import math
from pathlib import Path
import pickle
import tempfile
import warnings

import numpy as np
from sklearn.cluster import AgglomerativeClustering
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import adjusted_rand_score
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from automatic_review import atomic_private, load_rows

DUPLICATE_S = 2.0
K_SHOTS = (1, 2, 3, 5)
FRACTIONS = (.2, .5, .8)
TARGETS = (.99, .97)
HIDDEN_BASES = ('k3', 'chrono50', 'chrono80')
TEST_DAYS = 3
G_SHOTS = (0, 1, 2, 3)
ANCHOR_LAST = 2
ANCHOR_Q = .05
SIDE_SIGMA = .5
SIDE_FLOOR = .02
SIDE_WEIGHTS = (0., .25, .5, 1., 2.)
FUSION_ROWS = 20000
KNN = 3
PCA_MAX = 128
LDA_MAX = 48
SHRINK = .2
REFINE_TAU = .03
REFINE_GATE = .9
ROT_FLOOR = 1e-3
MIN_DECISIONS = 10
CURVE = (.5, .8, .9, .95, .98, .99, .995)
CUTS = tuple(np.round(np.linspace(.05, 1.3, 26), 3))
HEAD_STEPS = (50, 100, 200, 400, 800)


# --------------------------------------------------------------------------
# Inputs


def load_archive(path):
    """Return ``{clip id: (crops, weights)}`` with unit crops in time order."""
    with np.load(path, allow_pickle=False) as data:
        ids = np.asarray(data['ids'], dtype=np.int64)
        x = np.asarray(data['x'], dtype=np.float64)
        k = np.asarray(data['k']) if 'k' in data.files else np.arange(len(ids))
        q = np.asarray(data['q'], dtype=np.float64) if 'q' in data.files else np.ones(len(ids))
    if x.ndim != 2 or len(x) != len(ids) or len(k) != len(ids) or len(q) != len(ids):
        raise ValueError(f'{path.name}: inconsistent archive shapes')
    keep = np.isfinite(x).all(axis=1) & np.isfinite(q) & (np.linalg.norm(x, axis=1) > 0)
    ids, x, k, q = ids[keep], _unit(x[keep]), k[keep], np.clip(q[keep], 1e-3, 1)
    order = np.lexsort((k, ids))
    ids, x, q = ids[order], x[order], q[order]
    starts = np.flatnonzero(np.r_[True, ids[1:] != ids[:-1]])
    ends = np.r_[starts[1:], len(ids)]
    return {int(ids[a]): (x[a:b], q[a:b]) for a, b in zip(starts, ends)}


def anchor_pool(archive):
    """Keep crops that look like one of the last two (closest to take-off).

    The cut is the 5% quantile of the similarity between the last two crops of
    a clip, which are almost always the same person. Label-free.
    """
    pairs = [float(x[-1] @ x[-2]) for x, _ in archive.values() if len(x) >= 2]
    if not pairs:
        return archive, dict(cut=None, dropped=0)
    cut = float(np.quantile(pairs, ANCHOR_Q))
    out, dropped, total = {}, 0, 0
    for i, (x, w) in archive.items():
        total += len(x)
        if len(x) <= ANCHOR_LAST:
            out[i] = (x, w)
            continue
        keep = (x @ x[-ANCHOR_LAST:].T).max(axis=1) >= cut
        keep[-ANCHOR_LAST:] = True
        dropped += int((~keep).sum())
        out[i] = (x[keep], w[keep])
    return out, dict(cut=round(cut, 4), dropped=dropped, crops=total)


def load_side(paths, rows):
    """Board position and apparent height per clip, standardised per session."""
    raw = {}
    for path in paths:
        for line in Path(path).open():
            item = json.loads(line)
            if item.get('n') and item.get('feet') and item.get('height'):
                raw[int(item['id'])] = np.array([item['feet'][0], item['feet'][1], math.log(item['height'])])
    sessions = defaultdict(list)
    for c in rows:
        if c.id in raw:
            sessions[c.session].append(c.id)
    side = {}
    for ids in sessions.values():
        f = np.stack([raw[i] for i in ids])
        mad = np.median(np.abs(f - np.median(f, axis=0)), axis=0) * 1.4826
        scale = np.maximum(mad, 1e-3)
        for i, v in zip(ids, (f - np.median(f, axis=0)) / scale):
            side[i] = v
    return side


def side_scores(episode, side, roster):
    """Kernel density of a query's board position among same-session references."""
    out = np.full((len(episode.queries), len(roster)), 1 / max(1, len(roster)))
    has = np.zeros(len(episode.queries), dtype=bool)
    refs = [np.array([side[r.id] for r in episode.refs
                      if r.diver == d and r.session == episode.session and r.id in side]).reshape(-1, 3)
            for d in roster]
    if not side or not roster or not any(len(r) for r in refs):
        return out, has
    for n, q in enumerate(episode.queries):
        if q.id not in side:
            continue
        dens = np.array([np.exp(-((r - side[q.id]) ** 2).sum(axis=1) / (2 * SIDE_SIGMA ** 2)).mean()
                         if len(r) else 0. for r in refs])
        p = dens + SIDE_FLOOR
        out[n], has[n] = p / p.sum(), True
    return out, has


def _unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-12)


def _clip_mean(crops, weights):
    return _unit((crops * weights[:, None]).sum(axis=0))


def split_sessions(rows):
    days = sorted({c.day for c in rows if c.diver})
    if len(days) <= TEST_DAYS + 1:
        raise ValueError('Need at least two development dates')
    test = set(days[-TEST_DAYS:])
    sessions = defaultdict(list)
    for c in rows:
        sessions[c.session].append(c)
    dev, held = {}, {}
    for session, clips in sessions.items():
        day = min(c.day for c in clips)
        if not any(c.diver for c in clips):
            continue
        if day in test:
            held[session] = clips
        elif day < min(test):
            dev[session] = clips
    return dev, held


# --------------------------------------------------------------------------
# Episodes (model independent)


@dataclass
class Episode:
    family: str
    session: str
    fold: str
    refs: tuple
    queries: tuple
    hidden: int | None = None
    rotation: dict = field(default_factory=dict)


def _duplicate(clip, refs):
    return any(abs(clip.time - r.time) <= DUPLICATE_S for r in refs)


def _episode(family, cases, refs, candidates, hidden=None):
    refs = [r for r in refs if r.diver and r.status == 'kept']
    ref_ids = {r.id for r in refs}
    queries = [c for c in candidates if c.id not in ref_ids and not _duplicate(c, refs)]
    return Episode(family, cases[0].session, cases[0].day, tuple(refs), tuple(queries), hidden)


def episodes_for(cases, seeds):
    """All reveal states of one session; ``cases`` are kept and rejected clips."""
    cases = sorted(cases, key=lambda c: (c.time, c.id))
    kept = [c for c in cases if c.diver]
    result = []
    for k in K_SHOTS:
        seen, refs = Counter(), []
        for c in kept:
            if seen[c.diver] < k:
                seen[c.diver] += 1
                refs.append(c)
        result.append(_episode(f'k{k}', cases, refs, cases))
    for f in FRACTIONS:
        n = int(len(cases) * f)
        result.append(_episode(f'chrono{round(f * 100)}', cases, cases[:n], cases[n:]))
        for seed in range(seeds):
            order = np.random.default_rng(seed).permutation(len(cases))
            shown = {cases[i].id for i in order[:n]}
            result.append(_episode(f'random{round(f * 100)}', cases,
                                   [c for c in cases if c.id in shown],
                                   [c for c in cases if c.id not in shown]))
    bases = {e.family: e for e in result}
    for name in HIDDEN_BASES:
        base = bases[name]
        for person in sorted({r.diver for r in base.refs}):
            rest = [r for r in base.refs if r.diver != person]
            own = [c for c in base.queries + base.refs if c.diver == person]
            if rest and own:
                result.append(_episode(f'hidden-{name}', cases, rest,
                                       sorted(own, key=lambda c: (c.time, c.id)), person))
    return result


def history_episodes(sessions):
    """Protocol G per query session. ``sessions`` maps session -> kept and rejected clips.

    References: every confirmed clip of earlier dates (all sessions), plus the
    first k confirmed dives of each diver on the query date (in time order,
    across that date's sessions).
    """
    by_day = defaultdict(list)
    for s, cases in sessions.items():
        by_day[min(c.day for c in cases)].append(s)
    days = sorted(by_day)
    result = defaultdict(list)
    for day in days:
        history = [c for d in days if d < day for s in by_day[d] for c in sessions[s]
                   if c.diver and c.status == 'kept']
        if not history:
            continue
        today = sorted((c for s in by_day[day] for c in sessions[s]), key=lambda c: (c.time, c.id))
        for k in G_SHOTS:
            seen, first = Counter(), []
            for c in today:
                if c.diver and seen[c.diver] < k:
                    seen[c.diver] += 1
                    first.append(c)
            for s in by_day[day]:
                cases = sorted(sessions[s], key=lambda c: (c.time, c.id))
                result[s].append(_episode(f'g{k}', cases, history + first, cases))
        for s in by_day[day]:
            cases = sorted(sessions[s], key=lambda c: (c.time, c.id))
            known = {c.diver for c in history}
            for person in sorted({c.diver for c in cases if c.diver} & known):
                rest = [c for c in history if c.diver != person]
                result[s].append(_episode('hidden-g0', cases, rest,
                                          [c for c in cases if c.diver == person], person))
    return dict(result)


def attach_rotation(episodes, cases, cache=None):
    """Turn-timing distributions; queries are every unrevealed clip, blind.

    ``cache`` maps (session, sorted reference ids) to the scores and is only
    ever read for the same inputs.
    """
    from rotation_metric import scores

    session = cases[0].session if cases else None
    for e in episodes:
        refs = [r for r in e.refs if r.session == session]
        ref_ids = {r.id for r in refs}
        key = (session, tuple(sorted(ref_ids)), tuple(sorted(c.id for c in cases)))
        if cache is not None and key in cache:
            out = cache[key]
        else:
            blind = [replace(c, diver=None, status='pending', reviewed='')
                     for c in cases if c.id not in ref_ids]
            out = scores(refs, blind) if refs else {}
            if cache is not None:
                cache[key] = out
        wanted = {q.id for q in e.queries}
        e.rotation = {k: v for k, v in out.items() if k in wanted}


# --------------------------------------------------------------------------
# Transforms (fitted on DEV sessions only)


def _session_mean(archive, ids):
    vectors = [_clip_mean(*archive[i]) for i in ids if i in archive]
    return np.mean(vectors, axis=0) if vectors else None


def _centred(archive, ids):
    mean = _session_mean(archive, ids)
    return {i: (_unit(archive[i][0] - mean), archive[i][1]) for i in ids if i in archive}


def _training_set(archive, sessions):
    """Centred clip vectors and crops with (session, diver) classes."""
    clips, crops = [], []
    for session, rows in sessions.items():
        view = _centred(archive, [c.id for c in rows])
        for c in rows:
            if c.diver and c.status == 'kept' and c.id in view:
                x, w = view[c.id]
                clips.append((_clip_mean(x, w), (session, c.diver), session))
                crops.extend((v, (session, c.diver), session) for v in x)
    return clips, crops


class Transform:
    """raw | centred | wccn | lda | head, applied to every crop of a session."""

    def __init__(self, kind, archive, train=None, head=None):
        self.kind, self.archive, self.head = kind, archive, head
        if kind in ('wccn', 'lda'):
            clips, _ = _training_set(archive, train)
            self.mean, self.matrix = _whitener(np.stack([v for v, _, _ in clips]),
                                               [y for _, y, _ in clips], lda=kind == 'lda')

    def session(self, ids):
        if self.kind == 'raw':
            return {i: self.archive[i] for i in ids if i in self.archive}
        view = _centred(self.archive, ids)
        if self.kind == 'centred':
            return view
        if self.kind == 'head':
            return {i: (_unit(self.head(x)), w) for i, (x, w) in view.items()}
        return {i: (_unit((x - self.mean) @ self.matrix), w) for i, (x, w) in view.items()}


def _whitener(x, labels, *, lda):
    mean = x.mean(axis=0)
    centred = x - mean
    _, _, vt = np.linalg.svd(centred, full_matrices=False)
    pca = vt[:max(1, min(PCA_MAX, len(x) - 1, x.shape[1]))].T
    p = centred @ pca
    classes, inverse = np.unique([f'{a}\0{b}' for a, b in labels], return_inverse=True)
    means = np.zeros((len(classes), p.shape[1]))
    np.add.at(means, inverse, p)
    counts = np.bincount(inverse, minlength=len(classes)).astype(float)
    means /= counts[:, None]
    within = p - means[inverse]
    sw = within.T @ within / max(1, len(p) - len(classes))
    sw = (1 - SHRINK) * sw + SHRINK * np.trace(sw) / len(sw) * np.eye(len(sw))
    values, vectors = np.linalg.eigh(sw)
    white = vectors / np.sqrt(np.maximum(values, 1e-9 * values.max()))
    matrix = pca @ white
    if lda:
        between = (means - p.mean(axis=0)) @ white * np.sqrt(counts)[:, None]
        _, _, bt = np.linalg.svd(between, full_matrices=False)
        matrix = matrix @ bt[:max(1, min(LDA_MAX, len(classes) - 1, len(bt)))].T
    return mean, matrix


# --------------------------------------------------------------------------
# Projection head: supervised contrastive, negatives from the same session


class Head:
    def __init__(self, layers):
        self.layers = [(w.copy(), b.copy()) for w, b in layers]

    def __call__(self, x):
        for i, (w, b) in enumerate(self.layers):
            x = x @ w + b
            if i < len(self.layers) - 1:
                x = np.maximum(x, 0)
        return x


def train_head(crops, *, hidden=0, steps=HEAD_STEPS, seed=0, batch=96, temperature=.1):
    """Return ``{steps: Head}`` checkpoints trained on (vector, class, session)."""
    import torch

    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    x = torch.tensor(np.stack([v for v, _, _ in crops]), dtype=torch.float32)
    names = [f'{a}\0{b}' for _, (a, b), _ in crops]
    y = torch.tensor(np.unique(names, return_inverse=True)[1])
    by_session = defaultdict(list)
    for i, (_, _, s) in enumerate(crops):
        by_session[s].append(i)
    groups = [np.array(v) for v in by_session.values() if len({names[i] for i in v}) >= 2]
    sizes = np.array([len(g) for g in groups], dtype=float)
    dim, out = x.shape[1], min(128, x.shape[1])
    if hidden:
        net = torch.nn.Sequential(torch.nn.Linear(dim, hidden), torch.nn.ReLU(),
                                  torch.nn.Dropout(.2), torch.nn.Linear(hidden, out))
    else:
        net = torch.nn.Sequential(torch.nn.Linear(dim, out))
    optimiser = torch.optim.AdamW(net.parameters(), lr=1e-3, weight_decay=1e-2)
    checkpoints = {}
    for step in range(1, max(steps) + 1):
        group = groups[rng.choice(len(groups), p=sizes / sizes.sum())]
        pick = torch.tensor(rng.choice(group, size=min(batch, len(group)), replace=False))
        z = torch.nn.functional.normalize(net(x[pick]), dim=1)
        labels = y[pick]
        sim = z @ z.T / temperature
        eye = torch.eye(len(pick), dtype=torch.bool)
        sim = sim.masked_fill(eye, -1e9)
        log_prob = sim - torch.logsumexp(sim, dim=1, keepdim=True)
        positive = (labels[:, None] == labels[None, :]) & ~eye
        has = positive.any(dim=1)
        if not has.any():
            continue
        loss = -(log_prob * positive).sum(dim=1)[has] / positive.sum(dim=1)[has]
        optimiser.zero_grad()
        loss.mean().backward()
        optimiser.step()
        if step in steps:
            net.eval()
            linear = [m for m in net if isinstance(m, torch.nn.Linear)]
            checkpoints[step] = Head([(m.weight.detach().numpy().T.astype(np.float64),
                                       m.bias.detach().numpy().astype(np.float64)) for m in linear])
            net.train()
    return checkpoints


def _loo_accuracy(view, rows):
    """Within-session leave-one-out nearest-neighbour accuracy (early stopping)."""
    clips = [c for c in rows if c.diver and c.id in view]
    if len(clips) < 3:
        return 0., 0
    v = np.stack([_clip_mean(*view[c.id]) for c in clips])
    sim = v @ v.T
    times = np.array([c.time for c in clips])
    sim[np.abs(times[:, None] - times[None, :]) <= DUPLICATE_S] = -np.inf
    labels = np.array([c.diver for c in clips])
    return float((labels[sim.argmax(axis=1)] == labels).sum()), len(clips)


# --------------------------------------------------------------------------
# Models


@dataclass(frozen=True)
class Model:
    name: str
    sources: tuple  # archive names
    combine: str  # single | concat | sum
    transform: str
    agg: str  # centroid | knn | maxmean
    refine: bool = False


def default_models(names, torch_ok):
    transforms = [('raw', 'centroid'), ('raw', 'knn'), ('raw', 'maxmean'), ('centred', 'knn'),
                  ('wccn', 'knn'), ('lda', 'knn')]
    if torch_ok:
        transforms += [('head', 'knn')]
    result = []
    for a in names:
        for t, agg in transforms:
            result.append(Model(f'{a}:{t}-{agg}', (a,), 'single', t, agg))
        result.append(Model(f'{a}:wccn-knn-refine', (a,), 'single', 'wccn', 'knn', True))
        if torch_ok:
            result.append(Model(f'{a}:head-knn-refine', (a,), 'single', 'head', 'knn', True))
    if len(names) > 1:
        result += [Model('concat:wccn-knn', tuple(names), 'concat', 'wccn', 'knn'),
                   Model('sum:wccn-knn', tuple(names), 'sum', 'wccn', 'knn'),
                   Model('sum:wccn-knn-refine', tuple(names), 'sum', 'wccn', 'knn', True)]
    return result


def fit_transforms(model, archives, dev, folds, cache, by_fold=None):
    """Per DEV fold (trained without that date) and 'test' (all DEV).

    ``by_fold[source][date]`` replaces the archive for that DEV fold.
    """
    fits = {}
    for source in model.sources:
        key = (source, model.transform)
        if key not in cache:
            cache[key] = _fit_all(model.transform, archives[source], dev, folds,
                                  (by_fold or {}).get(source, {}))
        fits[source] = cache[key]
    return fits


def _fit_all(kind, archive, dev, folds, by_fold=None):
    by_fold = by_fold or {}

    def own(f):
        return by_fold.get(f, archive)

    if kind in ('raw', 'centred'):
        one = Transform(kind, archive)
        return {**{f: Transform(kind, own(f)) if f in by_fold else one for f in folds}, 'test': one}, {}
    if kind in ('wccn', 'lda'):
        result = {f: Transform(kind, own(f), {s: r for s, r in dev.items() if r[0].day != f})
                  for f in folds}
        result['test'] = Transform(kind, archive, dev)
        return result, {}
    # The head's step count is chosen by leave-one-date-out within DEV.
    heads, score = {}, defaultdict(lambda: np.zeros(2))
    for f in folds:
        train = {s: r for s, r in dev.items() if r[0].day != f}
        heads[f] = train_head(_training_set(own(f), train)[1])
        for steps, head in heads[f].items():
            transform = Transform('head', own(f), head=head)
            for rows in (r for r in dev.values() if r[0].day == f):
                score[steps] += _loo_accuracy(transform.session([c.id for c in rows]), rows)
    best = max(HEAD_STEPS, key=lambda s: (score[s][0] / max(1, score[s][1]), -s))
    result = {f: Transform('head', own(f), head=heads[f][best]) for f in folds}
    result['test'] = Transform('head', archive, head=train_head(_training_set(archive, dev)[1])[best])
    return result, dict(head_steps=int(best))


class SessionView:
    """Transformed clip vectors and clip-to-clip similarities of one session.

    With ``groups`` (lists of ids, one per session) each group is transformed
    on its own, as a session, and only ``keep`` ids are retained.
    """

    def __init__(self, model, fits, fold, ids, archives, groups=None, keep=None):
        self.parts = []
        groups = groups or [ids]
        ids = [i for g in groups for i in g if keep is None or i in keep]

        def merged(source):
            out = {}
            for g in groups:
                out.update(fits[source][0][fold].session(g))
            return out

        if model.combine == 'concat':
            views = [merged(s) for s in model.sources]
            common = [i for i in ids if all(i in v for v in views)]
            vectors = {i: _unit(np.concatenate([_clip_mean(*v[i]) for v in views])) for i in common}
            self.parts.append(self._build(vectors, None, model.agg))
        else:
            for s in model.sources:
                view = merged(s)
                vectors = {i: _clip_mean(*view[i]) for i in ids if i in view}
                self.parts.append(self._build(vectors, view, model.agg))

    @staticmethod
    def _build(vectors, view, agg):
        order = list(vectors)
        index = {i: n for n, i in enumerate(order)}
        v = np.stack([vectors[i] for i in order]) if order else np.zeros((0, 1))
        if agg == 'maxmean' and order:
            crops = np.concatenate([view[i][0] for i in order])
            lengths = np.array([len(view[i][0]) for i in order])
            starts = np.r_[0, np.cumsum(lengths)[:-1]]
            gram = crops @ crops.T
            best = np.maximum.reduceat(gram, starts, axis=1)
            mean = np.add.reduceat(best, starts, axis=0) / lengths[:, None]
            pair = .5 * (mean + mean.T)
        else:
            pair = v @ v.T
        return index, v, pair


def visual_scores(view, episode, model):
    """Per query a score per roster diver (cosine scale), NaN when absent.

    Only reference labels are read. Queries are identified by id alone.
    """
    roster = sorted({r.diver for r in episode.refs})
    out = np.full((len(episode.queries), len(roster)), np.nan)
    if not roster:
        return roster, out
    tables = []
    for index, v, pair in view.parts:
        table = np.full_like(out, np.nan)
        refs = [[index[r.id] for r in episode.refs if r.diver == d and r.id in index] for d in roster]
        rows = [n for n, q in enumerate(episode.queries) if q.id in index]
        if rows:
            q_index = np.array([index[episode.queries[n].id] for n in rows])
            for j, members in enumerate(refs):
                if not members:
                    continue
                if model.agg == 'centroid':
                    table[rows, j] = v[q_index] @ _unit(v[members].mean(axis=0))
                else:
                    top = np.sort(pair[np.ix_(q_index, members)], axis=1)[:, -KNN:]
                    table[rows, j] = top.mean(axis=1)
            if model.refine:
                table[rows] = .5 * table[rows] + .5 * _refined(index, v, pair, refs, q_index, model)
        tables.append(table)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        out = np.nanmean(np.stack(tables), axis=0) if len(tables) > 1 else tables[0]
    return roster, out


def _refined(index, v, pair, refs, q_index, model):
    """Prototype refinement with confident unlabeled session clips, leave-self-out."""
    labelled = {m for members in refs for m in members}
    pool = np.array([n for n in range(len(v)) if n not in labelled])
    result = np.full((len(q_index), len(refs)), np.nan)
    if not len(pool):
        return result
    knn = np.full((len(pool), len(refs)), -np.inf)
    for j, members in enumerate(refs):
        if members:
            knn[:, j] = np.sort(pair[np.ix_(pool, members)], axis=1)[:, -KNN:].mean(axis=1)
    logits = knn / REFINE_TAU
    logits -= logits.max(axis=1, keepdims=True)
    p = np.exp(logits)
    p /= p.sum(axis=1, keepdims=True)
    w = np.where(p >= REFINE_GATE, p, 0.)
    extra = w.T @ v[pool]
    base = np.stack([v[m].sum(axis=0) if m else np.zeros(v.shape[1]) for m in refs])
    where = {n: k for k, n in enumerate(pool)}
    for row, n in enumerate(q_index):
        own = w[where[n]][:, None] * v[n][None] if n in where else 0.
        protos = _unit(base + extra - own)
        result[row] = protos @ v[n]
        result[row, [j for j, m in enumerate(refs) if not m]] = np.nan
    return result


# --------------------------------------------------------------------------
# Records, fusion, calibration


@dataclass
class Table:
    family: np.ndarray
    fold: np.ndarray
    clip: np.ndarray
    kind: np.ndarray  # kept | reject | hidden
    truth: np.ndarray  # roster index of the true diver, -1 if absent
    scores: np.ndarray  # N x R visual
    rotation: np.ndarray  # N x R timing probabilities
    has_rotation: np.ndarray
    counts: np.ndarray  # N x R confirmations per roster diver
    mask: np.ndarray  # N x R roster slot is used
    divers: np.ndarray  # N x R diver id per slot, -1 when unused
    side: np.ndarray  # N x R board-position probabilities
    has_side: np.ndarray

    def take(self, keep):
        return Table(*(getattr(self, f)[keep] for f in self.__dataclass_fields__))


def build_table(model, views, episodes, side=None):
    """Score every episode of every session; ``views`` maps session -> SessionView."""
    rows = []
    for session, view in views.items():
        for e in episodes.get(session, ()):
            roster, table = visual_scores(view, e, model)
            side_p, side_has = side_scores(e, side or {}, roster)
            counts = Counter(r.diver for r in e.refs)
            for n, q in enumerate(e.queries):
                kind = 'hidden' if e.hidden else 'reject' if q.status == 'rejected' else 'kept'
                truth = roster.index(q.diver) if q.diver in roster and kind != 'reject' else -1
                rot = e.rotation.get(q.id)
                rows.append((e.family, e.fold, q.id, kind, truth, table[n],
                             np.array([rot.get(d, 0.) for d in roster]) if rot else
                             np.full(len(roster), 1 / max(1, len(roster))),
                             bool(rot), np.array([counts[d] for d in roster], dtype=float),
                             roster, side_p[n], side_has[n]))
    width = max([len(r[5]) for r in rows] + [1])

    def pad(values, fill):
        out = np.full((len(rows), width), fill, dtype=float)
        for n, v in enumerate(values):
            out[n, :len(v)] = v
        return out

    return Table(np.array([r[0] for r in rows]), np.array([r[1] for r in rows]),
                 np.array([r[2] for r in rows], dtype=np.int64), np.array([r[3] for r in rows]),
                 np.array([r[4] for r in rows], dtype=int), pad([r[5] for r in rows], np.nan),
                 pad([r[6] for r in rows], 0.), np.array([r[7] for r in rows]),
                 pad([r[8] for r in rows], 0.), pad([np.ones(len(r[5])) for r in rows], 0.) > 0,
                 pad([r[9] for r in rows], -1).astype(np.int64), pad([r[10] for r in rows], 1.),
                 np.array([r[11] for r in rows], dtype=bool))


def fused(table, tau, weight, side_weight=0.):
    """Log-linear fusion of visual scores, rotation timing and board position."""
    has_visual = np.isfinite(table.scores) & table.mask
    logits = np.where(has_visual, np.nan_to_num(table.scores) / tau, 0.)
    if weight:
        logits = logits + weight * np.log(table.rotation + ROT_FLOOR) * table.has_rotation[:, None]
    if side_weight:
        logits = logits + side_weight * np.log(table.side) * table.has_side[:, None]
    ranked = table.mask & (has_visual.any(axis=1) | (weight > 0) & table.has_rotation
                           | (side_weight > 0) & table.has_side)[:, None]
    logits = np.where(ranked, logits, -np.inf)
    top = np.max(logits, axis=1, keepdims=True)
    p = np.exp(logits - np.where(np.isfinite(top), top, 0))
    p /= np.maximum(p.sum(axis=1, keepdims=True), 1e-300)
    return p, ranked.any(axis=1), has_visual.any(axis=1)


def fit_fusion(table, rotation, side=False):
    use = (table.kind == 'kept') & (table.truth >= 0) & (table.mask.sum(axis=1) >= 2)
    if use.sum() > FUSION_ROWS:  # a fixed subsample keeps the grid search cheap
        keep = np.random.default_rng(0).choice(np.flatnonzero(use), FUSION_ROWS, replace=False)
        use = np.zeros(len(use), dtype=bool)
        use[keep] = True
    sub = table.take(use)
    best = (np.inf, 1., 0., 0.)
    if not use.any():
        return dict(tau=best[1], rotation_weight=best[2], side_weight=best[3])
    for tau in np.geomspace(.001, .5, 19):
        for weight in ((0., .25, .5, .75, 1., 1.5, 2.) if rotation else (0.,)):
            for side_weight in (SIDE_WEIGHTS if side else (0.,)):
                p, ranked, _ = fused(sub, tau, weight, side_weight)
                # Same rows for every setting: an unranked row is a uniform guess.
                hit = np.where(ranked, p[np.arange(len(p)), sub.truth], 1 / sub.mask.sum(axis=1))
                nll = -np.mean(np.log(np.maximum(hit, 1e-9)))
                best = min(best, (nll, float(tau), float(weight), float(side_weight)))
    return dict(tau=best[1], rotation_weight=best[2], side_weight=best[3])


def _fuse(table, params):
    return fused(table, params['tau'], params['rotation_weight'], params.get('side_weight', 0.))


def decision_features(table, params):
    p, ranked, has_visual = _fuse(table, params)
    order = np.argsort(-p, axis=1)
    rows = np.arange(len(p))
    top, second = order[:, 0], order[:, 1] if p.shape[1] > 1 else order[:, 0]
    p1 = p[rows, top]
    p2 = np.where(table.mask.sum(axis=1) > 1, p[rows, second], 0.)
    s = np.where(np.isfinite(table.scores) & table.mask, table.scores, -1.)
    s_top = s[rows, top]
    others = s.copy()
    others[rows, top] = -1.
    clipped = np.clip(p1, 1e-6, 1 - 1e-6)
    x = np.stack([np.log(clipped / (1 - clipped)), p1 - p2, s_top, s_top - others.max(axis=1),
                  np.log1p(table.counts[rows, top]), np.log(np.maximum(1, table.mask.sum(axis=1))),
                  has_visual.astype(float), table.rotation[rows, top] * table.has_rotation], axis=1)
    return x, order, ranked


def _weights(table, seeds):
    # Each reveal state counts once: the random masks share one unit.
    w = np.ones(len(table.family))
    w[np.char.startswith(table.family.astype(str), 'random')] = 1 / max(1, seeds)
    return w


class Calibrator:
    """Platt-style logistic on decision features, optional isotonic on top."""

    def __init__(self, x, y, w, isotonic=False):
        self.constant = None
        if len(set(y.tolist())) < 2:
            self.constant = float(np.mean(y)) if len(y) else 0.
            return
        self.scaler = StandardScaler().fit(x)
        self.model = LogisticRegression(C=.5, max_iter=1000).fit(self.scaler.transform(x), y,
                                                                  sample_weight=w)
        self.iso = None
        if isotonic:
            raw = self.model.predict_proba(self.scaler.transform(x))[:, 1]
            self.iso = IsotonicRegression(out_of_bounds='clip').fit(raw, y, sample_weight=w)

    def __call__(self, x):
        if self.constant is not None:
            return np.full(len(x), self.constant)
        p = self.model.predict_proba(self.scaler.transform(x))[:, 1]
        return self.iso.predict(p) if self.iso is not None else p


def probabilities(train, apply, rotation, isotonic, seeds, side=False):
    params = fit_fusion(train, rotation, side)
    x, _, ranked = decision_features(train, params)
    correct = _correct(train, params)
    calibrator = Calibrator(x[ranked], correct[ranked], _weights(train, seeds)[ranked], isotonic)
    xa, order, ranked_a = decision_features(apply, params)
    return np.where(ranked_a, calibrator(xa), 0.), order, ranked_a, params


def _correct(table, params):
    p, ranked, _ = _fuse(table, params)
    return ranked & (table.truth >= 0) & (p.argmax(axis=1) == table.truth)


# --------------------------------------------------------------------------
# Metrics


def wilson(correct, total, z=1.96):
    if not total:
        return None
    p = correct / total
    denominator = 1 + z * z / total
    centre = p + z * z / (2 * total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return round((centre - spread) / denominator, 4)


def choose_threshold(prob, correct, weights, target, minimum=MIN_DECISIONS):
    """Lowest probability cut whose weighted precision reaches the target."""
    order = np.argsort(-prob, kind='stable')
    p, c, w = prob[order], correct[order].astype(float), weights[order]
    assigned, hits = np.cumsum(w), np.cumsum(w * c)
    last = np.r_[p[1:] != p[:-1], True]  # ties are accepted together
    ok = last & (assigned >= minimum) & (hits >= target * assigned) & (p > 0)
    return float(p[np.flatnonzero(ok)[-1]]) if ok.any() else math.inf


def ranking_report(table, order, ranked):
    report = {}
    for family in sorted(set(table.family.tolist())):
        sel = (table.family == family) & (table.kind == 'kept')
        if not sel.any() or family.startswith('hidden'):
            continue
        truth, o = table.truth[sel], order[sel]
        good = ranked[sel] & (truth >= 0)
        first = good & (o[:, 0] == truth)
        three = good & (o[:, :3] == truth[:, None]).any(axis=1)
        known = truth >= 0
        report[family] = dict(queries=int(sel.sum()), unseen_diver=int((~known).sum()),
                              missing=int((~ranked[sel]).sum()),
                              top1=round(float(first.mean()), 4), top3=round(float(three.mean()), 4),
                              top1_known=round(float(first[known].mean()), 4) if known.any() else None,
                              top1_scored=round(float(first[good].mean()), 4) if good.any() else None,
                              top3_scored=round(float(three[good].mean()), 4) if good.any() else None)
    return report


def decision_report(table, prob, order, ranked, cut):
    assign = ranked & (prob >= cut)
    right = assign & (table.truth >= 0) & (order[:, 0] == table.truth)
    report = {}
    groups = sorted(set(table.family.tolist())) + ['all']
    for family in groups:
        if family.startswith('hidden'):
            continue
        sel = (table.kind != 'hidden') & (
            ~np.char.startswith(table.family.astype(str), 'hidden') if family == 'all'
            else table.family == family)
        n, a, c = int(sel.sum()), int(assign[sel].sum()), int(right[sel].sum())
        kept = int((sel & (table.kind == 'kept')).sum())
        report[family] = dict(assigned=a, correct=c, precision=round(c / a, 4) if a else None,
                              wilson95=wilson(c, a), coverage=round(a / n, 4) if n else None,
                              recall=round(c / kept, 4) if kept else None,
                              rejects_assigned=int((assign & sel & (table.kind == 'reject')).sum()))
    hidden = {}
    for family in sorted({f for f in table.family.tolist() if f.startswith('hidden-')}):
        sel = table.family == family
        hidden[family.removeprefix('hidden-')] = dict(
            trials=int(sel.sum()), false_accepts=int(assign[sel].sum()),
            distinct=len(set(table.clip[sel & assign].tolist())))
    rejects = table.kind == 'reject'
    unseen = (table.kind == 'kept') & (table.truth < 0)
    report['open_set'] = dict(hidden=hidden, rejects=dict(
        scored=int((rejects & ranked).sum()), false_accepts=int((rejects & assign).sum()),
        distinct=len(set(table.clip[rejects & assign].tolist()))), unseen_diver=dict(
        queries=int(unseen.sum()), false_accepts=int((unseen & assign).sum())))
    return report


def curve(prob, correct, weights):
    rows = []
    for level in CURVE:
        cut = choose_threshold(prob, correct, weights, level)
        a = prob >= cut
        rows.append(dict(precision_target=level, coverage=round(float(weights[a].sum() / weights.sum()), 4)
                         if weights.sum() else None))
    return rows


# --------------------------------------------------------------------------
# Protocol C: label-free clustering


def cluster_session(view, rows, cut):
    kept = [c for c in rows if c.diver]
    index, v, _ = view.parts[0] if len(view.parts) == 1 else _stacked(view)
    present = [c for c in kept if c.id in index]
    missing = len(kept) - len(present)
    if len(present) < 2:
        labels = np.zeros(len(present), dtype=int)
    else:
        x = v[[index[c.id] for c in present]]
        labels = AgglomerativeClustering(n_clusters=None, metric='cosine', linkage='average',
                                         distance_threshold=cut).fit_predict(x)
    truth = np.array([c.diver for c in present])
    impure = 0
    for k in np.unique(labels):
        members = truth[labels == k]
        impure += len(members) - Counter(members.tolist()).most_common(1)[0][1]
    clusters = len(np.unique(labels)) if len(present) else 0
    ari = adjusted_rand_score(truth, labels) if len(present) >= 2 else None
    # Reference: one bucket per session named after its most frequent diver.
    bucket = 1 + len(kept) - Counter(c.diver for c in kept).most_common(1)[0][1] if kept else 0
    return dict(clips=len(kept), divers=len({c.diver for c in kept}), clusters=clusters,
                impure=impure, missing=missing, taps=clusters + impure + missing, ari=ari,
                one_bucket_taps=bucket)


def _stacked(view):
    common = set.intersection(*(set(index) for index, _, _ in view.parts))
    order = sorted(common)
    v = np.concatenate([part[1][[part[0][i] for i in order]] for part in view.parts], axis=1)
    return {i: n for n, i in enumerate(order)}, _unit(v), None


def _cluster_totals(results):
    if not results:
        return {}
    clips = sum(r['clips'] for r in results)
    taps = sum(r['taps'] for r in results)
    aris = [r['ari'] for r in results if r['ari'] is not None]
    present = clips - sum(r['missing'] for r in results)
    return dict(sessions=len(results), clips=clips, divers=sum(r['divers'] for r in results),
                clusters=sum(r['clusters'] for r in results),
                purity=round(1 - sum(r['impure'] for r in results) / max(1, present), 4),
                ari_mean=round(float(np.mean(aris)), 4) if aris else None,
                taps=taps, taps_naming_every_clip=clips,
                taps_one_bucket=sum(r['one_bucket_taps'] for r in results),
                taps_saved=round(1 - taps / clips, 4) if clips else None)


def clustering(views_dev, views_test, dev, test, folds):
    """Choose the distance cut on DEV (leave-one-date-out for DEV numbers)."""
    grid = {cut: {s: cluster_session(views_dev[s], dev[s], cut) for s in dev} for cut in CUTS}

    def best(sessions):
        return min(CUTS, key=lambda cut: (sum(grid[cut][s]['taps'] for s in sessions), cut))

    dev_results = []
    for f in folds:
        cut = best([s for s in dev if dev[s][0].day != f])
        dev_results += [grid[cut][s] for s in dev if dev[s][0].day == f]
    cut = best(list(dev))
    return dict(cut=cut, dev=_cluster_totals(dev_results),
                test=_cluster_totals([cluster_session(views_test[s], test[s], cut) for s in test]))


# --------------------------------------------------------------------------
# Driver


def _variants(args):
    out = {'visual': (False, False)}
    if args.rotation:
        out['fusion'] = (True, False)
    if args.side is not None:
        out['side'] = (False, True)
        if args.rotation:
            out['fusion_side'] = (True, True)
    return out


def _protocols(dev_table, test_table, use_rotation, use_side, args):
    """Calibrate on DEV (nested out-of-fold for DEV numbers), threshold on DEV, apply to TEST."""
    folds = sorted(set(dev_table.fold.tolist()))
    isotonic = args.calibration == 'isotonic'
    dev_prob = np.zeros(len(dev_table.family))
    dev_order = np.zeros(dev_table.scores.shape, dtype=int)
    dev_ranked = np.zeros(len(dev_prob), dtype=bool)
    for f in folds:
        inside = dev_table.fold == f
        prob, order, ranked, _ = probabilities(dev_table.take(~inside), dev_table.take(inside),
                                               use_rotation, isotonic, args.seeds, use_side)
        dev_prob[inside], dev_order[inside], dev_ranked[inside] = prob, order, ranked
    test_prob, test_order, test_ranked, params = probabilities(
        dev_table, test_table, use_rotation, isotonic, args.seeds, use_side)
    dev_right = dev_ranked & (dev_table.truth >= 0) & (dev_order[:, 0] == dev_table.truth)
    choice = ~np.char.startswith(dev_table.family.astype(str), 'hidden')
    weights = _weights(dev_table, args.seeds)
    decisions = {}
    for target in TARGETS:
        cut = choose_threshold(dev_prob[choice], dev_right[choice], weights[choice], target)
        decisions[str(target)] = dict(
            threshold=None if math.isinf(cut) else round(cut, 5),
            dev=decision_report(dev_table, dev_prob, dev_order, dev_ranked, cut),
            test=decision_report(test_table, test_prob, test_order, test_ranked, cut))
    result = dict(fusion=params,
                  ranking=dict(dev=ranking_report(dev_table, dev_order, dev_ranked),
                               test=ranking_report(test_table, test_order, test_ranked)),
                  decisions=decisions,
                  dev_risk_coverage=curve(dev_prob[choice], dev_right[choice], weights[choice]))
    private = [dict(id=int(c), family=str(fam), p=round(float(p), 5),
                    top3=[int(d[i]) for i in o[:3] if d[i] >= 0])
               for c, fam, o, d, p, r in zip(test_table.clip, test_table.family, test_order,
                                             test_table.divers, test_prob, test_ranked) if r]
    return result, (test_order, test_ranked), private


def _nearest(view, rows):
    """Per kept clip: best similarity to another clip of its diver, and to any other diver."""
    kept = [c for c in rows if c.diver and all(c.id in part[0] for part in view.parts)]
    if len(kept) < 2:
        return {}
    pair = np.mean([part[2][np.ix_(*[[part[0][c.id] for c in kept]] * 2)] for part in view.parts], axis=0)
    times = np.array([c.time for c in kept])
    labels = np.array([c.diver for c in kept])
    duplicate = np.abs(times[:, None] - times[None, :]) <= DUPLICATE_S
    out = {}
    for n, c in enumerate(kept):
        same = (labels == labels[n]) & ~duplicate[n]
        other = labels != labels[n]
        out[c.id] = (float(pair[n, same].max()) if same.any() else math.nan,
                     float(pair[n, other].max()) if other.any() else math.nan)
    return out


def noise_ceiling(views, dev, test, table, order, ranked):
    """How many TEST errors are clips that match none of their labelled diver's other dives.

    A clip is an orphan when its best same-diver similarity that day is below
    the DEV median (``tau50``) or 10% quantile (``tau10``) of every clip's
    best similarity to another diver of its session.
    """
    stranger = [o for s in dev for _, o in _nearest(views[s], dev[s]).values() if np.isfinite(o)]
    if not stranger:
        return {}
    taus = dict(tau50=float(np.median(stranger)), tau10=float(np.quantile(stranger, .1)))
    near = {}
    for s in test:
        near.update(_nearest(views[s], test[s]))
    out = dict(taus={k: round(v, 4) for k, v in taus.items()},
               test_clips=dict(scored=int(sum(np.isfinite(a) for a, _ in near.values()))))
    for name, tau in taus.items():
        out['test_clips'][name] = sum(bool(a < tau) for a, _ in near.values() if np.isfinite(a))
    for family in ('k1', 'k3', 'chrono50', 'chrono80'):
        sel = (table.family == family) & (table.kind == 'kept') & (table.truth >= 0)
        if not sel.any():
            continue
        right = ranked & (order[:, 0] == table.truth)
        row = dict(errors=int((sel & ~right).sum()), correct=int((sel & right).sum()))
        for name, tau in taus.items():
            orphan = np.array([c in near and bool(near[c][0] < tau) for c in table.clip])
            row[f'errors_orphan_{name}'] = int((sel & ~right & orphan).sum())
            row[f'correct_orphan_{name}'] = int((sel & right & orphan).sum())
        row['errors_no_vector'] = int((sel & ~right & ~np.isin(table.clip, list(near))).sum())
        out[family] = row
    return out


def _day(rows):
    return min(c.day for c in rows)


def history_views(model, fits, sessions, fold_of, archives, g_episodes):
    """One view per query date: earlier dates' confirmed clips plus that date's clips."""
    by_day = defaultdict(list)
    for s, rows in sessions.items():
        by_day[_day(rows)].append(s)
    views, cache = {}, {}
    for s in g_episodes:
        day = _day(sessions[s])
        if day not in cache:
            earlier = [h for h in sessions if _day(sessions[h]) < day]
            groups = [[c.id for c in sessions[h]] for h in earlier + by_day[day]]
            keep = ({c.id for h in earlier for c in sessions[h] if c.diver}
                    | {c.id for q in by_day[day] for c in sessions[q]})
            cache[day] = SessionView(model, fits, fold_of[s], None, archives, groups, keep)
        views[s] = cache[day]
    return views


def evaluate(model, archives, dev, test, episodes, args, transform_cache, g_episodes=None):
    folds = sorted({rows[0].day for rows in dev.values()})
    fits = fit_transforms(model, archives, dev, folds, transform_cache, getattr(args, 'fold_archives', None))
    notes = {k: v for s in model.sources for k, v in fits[s][1].items()}
    sessions = {**dev, **test}
    fold_of = {**{s: r[0].day for s, r in dev.items()}, **dict.fromkeys(test, 'test')}
    views = {s: SessionView(model, fits, fold_of[s], [c.id for c in sessions[s]], archives) for s in sessions}
    side = getattr(args, 'side_data', None)
    dev_table = build_table(model, {s: views[s] for s in dev}, episodes, side)
    test_table = build_table(model, {s: views[s] for s in test}, episodes, side)
    out = dict(notes, clustering=clustering({s: views[s] for s in dev}, {s: views[s] for s in test},
                                            dev, test, folds))
    private = args.private.setdefault(model.name, {}) if args.output is not None else {}
    for variant, (rotation, use_side) in _variants(args).items():
        out[variant], (order, ranked), private[variant] = _protocols(dev_table, test_table, rotation,
                                                                     use_side, args)
        if variant == 'visual':
            out['noise_ceiling'] = noise_ceiling(views, dev, test, test_table, order, ranked)
    if g_episodes:
        g_views = history_views(model, fits, sessions, fold_of, archives, g_episodes)
        g_dev = build_table(model, {s: v for s, v in g_views.items() if s in dev}, g_episodes, side)
        g_test = build_table(model, {s: v for s, v in g_views.items() if s in test}, g_episodes, side)
        if len(g_dev.family) and len(g_test.family):
            out['history'] = {}
            for variant, (rotation, use_side) in _variants(args).items():
                out['history'][variant], _, private[f'history-{variant}'] = _protocols(
                    g_dev, g_test, rotation, use_side, args)
    return out


def leaderboard(results):
    rows = {}
    for name, result in results.items():
        for variant in ('visual', 'fusion', 'side', 'fusion_side'):
            if variant not in result:
                continue
            r = result[variant]
            test = r['ranking']['test']
            d99 = r['decisions']['0.99']['test']['all']
            d97 = r['decisions']['0.97']['test']['all']
            e = r['decisions']['0.99']['test']['open_set']
            row = dict(
                k1_top1=test.get('k1', {}).get('top1'), k3_top1=test.get('k3', {}).get('top1'),
                chrono50_top1=test.get('chrono50', {}).get('top1'),
                chrono80_top3=test.get('chrono80', {}).get('top3'),
                random80_top3=test.get('random80', {}).get('top3'),
                d99=[d99['correct'], d99['assigned'], d99['coverage']],
                d97=[d97['correct'], d97['assigned'], d97['coverage']],
                d99_hidden_fa=sum(h['false_accepts'] for h in e['hidden'].values()),
                d99_reject_fa=e['rejects']['false_accepts'],
                taps_saved=result['clustering']['test'].get('taps_saved'))
            g = result.get('history', {}).get(variant)
            if g:
                gt = g['ranking']['test']
                g99 = g['decisions']['0.99']['test']
                row.update({f'g{k}_top1': gt.get(f'g{k}', {}).get('top1') for k in G_SHOTS})
                row['g0_top3'] = gt.get('g0', {}).get('top3')
                row['g0_d99'] = [g99.get('g0', {}).get('correct'), g99.get('g0', {}).get('assigned'),
                                 g99.get('g0', {}).get('coverage')]
                row['g_d99_hidden_fa'] = sum(h['false_accepts'] for h in g99['open_set']['hidden'].values())
            rows[f'{name}/{variant}'] = row
    return rows


def _load(path, pool):
    archive = load_archive(path)
    if pool == 'anchor':
        return anchor_pool(archive)
    return archive, None


def run(args):
    rows = load_rows(args.rows)
    archives, args.fold_archives, pooling = {}, {}, {}
    for path in args.emb:
        name = path.stem
        if name in archives:
            raise ValueError(f'Duplicate archive name {name}')
        archives[name], pooling[name] = _load(path, args.pool)
        folds = path.with_suffix('.folds')
        if folds.is_dir():
            args.fold_archives[name] = {f.stem: _load(f, args.pool)[0] for f in sorted(folds.glob('*.npz'))}
    args.side_data = load_side(args.side, rows) if args.side is not None else None
    dev, test = split_sessions(rows)
    clips = {s: [c for c in r if c.status in ('kept', 'rejected')] for s, r in {**dev, **test}.items()}
    episodes = {s: episodes_for(c, args.seeds) for s, c in clips.items()}
    g_episodes = history_episodes(clips) if args.history else None
    if args.rotation:
        cache = {}
        if args.rotation_cache is not None and args.rotation_cache.exists():
            with args.rotation_cache.open('rb') as stream:
                cache = pickle.load(stream)
        size = len(cache)
        for s, c in clips.items():
            attach_rotation(episodes[s], c, cache)
            if g_episodes and s in g_episodes:
                attach_rotation(g_episodes[s], c, cache)
        if args.rotation_cache is not None and len(cache) > size:
            with tempfile.NamedTemporaryFile(dir=args.rotation_cache.parent, delete=False) as stream:
                pickle.dump(cache, stream)
            Path(stream.name).replace(args.rotation_cache)
    try:
        import torch
        torch.set_num_threads(args.threads)
        torch_ok = not args.no_head
    except ImportError:
        torch_ok = False
    models = [m for m in default_models(list(archives), torch_ok)
              if not args.models or any(fnmatch.fnmatch(m.name, p) for p in args.models)]
    summary = dict(dev_sessions=len(dev), test_sessions=len(test), seeds=args.seeds, pool=args.pool,
                   fold_archives={a: len(f) for a, f in args.fold_archives.items()},
                   side_clips=len(args.side_data) if args.side_data is not None else None)
    if args.pool != 'mean':
        summary['pooling'] = pooling
    for split, sessions in (('dev', dev), ('test', test)):
        kept = [c for r in sessions.values() for c in r if c.diver]
        rejected = [c for r in sessions.values() for c in r if c.status == 'rejected']
        summary[split] = dict(kept=len(kept), rejected=len(rejected), coverage={
            a: dict(kept=sum(c.id in x for c in kept), rejected=sum(c.id in x for c in rejected),
                    crops_per_clip=round(float(np.mean([len(x[c.id][0]) for c in kept if c.id in x]
                                                       or [0])), 2))
            for a, x in archives.items()})
    results, cache = {}, {}
    args.private = {}
    for model in models:
        results[model.name] = evaluate(model, archives, dev, test, episodes, args, cache, g_episodes)
    if args.output is not None:
        atomic_private(args.output, dict(mode='takeoff-bench', predictions=args.private))
    return dict(data=summary, leaderboard=leaderboard(results), models=results)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--rows', type=Path, required=True)
    parser.add_argument('--emb', type=Path, nargs='+', required=True)
    parser.add_argument('--rotation', action='store_true')
    parser.add_argument('--rotation-cache', type=Path, help='private pickle of rotation scores, reused')
    parser.add_argument('--history', action='store_true', help='protocol G')
    parser.add_argument('--side', type=Path, nargs='*', help='crop index files (board position, height)')
    parser.add_argument('--pool', choices=('mean', 'anchor'), default='mean')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--models', nargs='*', help='fnmatch patterns, e.g. "*:wccn-*"')
    parser.add_argument('--seeds', type=int, default=10)
    parser.add_argument('--threads', type=int, default=3)
    parser.add_argument('--calibration', choices=('platt', 'isotonic'), default='platt')
    parser.add_argument('--no-head', action='store_true')
    args = parser.parse_args(argv)
    with threadpool_limits(args.threads):
        report = run(args)
    print(json.dumps(report, allow_nan=False, indent=1))
    return report


if __name__ == '__main__':
    main()
