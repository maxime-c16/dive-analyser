"""Club-specific identity model for take-off crops, trained on DEV dates only.

Three steps, all writing private files with ``umask 077`` and printing
aggregates only:

``features``  Per-crop features of one frozen backbone (``takeoff_embed``
              loaders), cached incrementally under ``$D/feat/<name>.npz``.
              View 0 is the clean crop with the backbone's own test-time
              augmentation (identical to a ``takeoff_embed`` archive); views
              1..V are augmented copies (crop/scale jitter, mild colour, flip,
              downscale and blur that mimic far divers).
``export``    Writes view 0 of a cache as a ``takeoff_embed`` archive.
``train``     Trains a projection head on concatenated cached features.
              Classes are divers pooled across dates (``--classes diver``) or
              ``(session, diver)`` (``--classes session``). Noise-robust
              objective: cosine softmax with label smoothing plus supervised
              contrastive loss, where the highest-loss crops of every batch
              are dropped after a warm-up (small-loss selection). Feature
              augmentation draws a random cached view and drops input units.
              The step count and configuration are chosen by leave-one-date-out
              within DEV; TEST is never read. Writes ``--output`` (model trained
              on all DEV, every clip with crops) and ``<output stem>.folds/
              <date>.npz`` (the model trained without that DEV date, every
              clip), so DEV numbers downstream stay out-of-fold.
``finetune``  Partial fine-tuning of the SigLIP 2 re-id backbone (last blocks
              and its projection) on image crops with augmentation, same
              outputs as ``train``. Expensive: DEV folds are date blocks.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from automatic_review import load_rows

DUPLICATE_S = 2.0
STEPS = (150, 300, 600, 1000, 1600)


def _private_save(path: Path, **arrays):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.npz', delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        np.savez(staging, **arrays)
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def _unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-12)


# --------------------------------------------------------------------------
# Image augmentation (deterministic per crop and view)


def augment(rgb, rng):
    """One augmented copy of an RGB crop. Colour stays mild: suits are evidence."""
    import cv2

    h, w = rgb.shape[:2]
    area = rng.uniform(.75, 1.)
    aspect = np.exp(rng.uniform(-.1, .1))
    ch = int(round(min(h, h * np.sqrt(area / aspect))))
    cw = int(round(min(w, w * np.sqrt(area * aspect))))
    ch, cw = max(8, ch), max(8, cw)
    y0 = int(rng.integers(0, max(1, h - ch + 1)))
    x0 = int(rng.integers(0, max(1, w - cw + 1)))
    out = rgb[y0:y0 + ch, x0:x0 + cw]
    if rng.random() < .5:
        out = out[:, ::-1]
    hsv = cv2.cvtColor(np.ascontiguousarray(out), cv2.COLOR_RGB2HSV).astype(np.float32)
    hsv[..., 0] = (hsv[..., 0] + rng.uniform(-2, 2)) % 180
    hsv[..., 1] *= rng.uniform(.9, 1.1)
    hsv[..., 2] *= rng.uniform(.9, 1.1)
    out = cv2.cvtColor(np.clip(hsv, 0, 255).astype(np.uint8), cv2.COLOR_HSV2RGB)
    mean = out.mean()
    out = np.clip((out - mean) * rng.uniform(.9, 1.1) + mean, 0, 255).astype(np.uint8)
    if rng.random() < .6:  # a diver further away
        f = rng.uniform(.35, .8)
        small = cv2.resize(out, (max(4, int(cw * f)), max(8, int(ch * f))), interpolation=cv2.INTER_AREA)
        out = cv2.resize(small, (cw, ch), interpolation=cv2.INTER_LINEAR)
    if rng.random() < .3:
        out = cv2.GaussianBlur(out, (0, 0), rng.uniform(.3, 1.))
    if rng.random() < .3:
        ok, buf = cv2.imencode('.jpg', out[..., ::-1], [cv2.IMWRITE_JPEG_QUALITY, int(rng.integers(50, 90))])
        if ok:
            out = cv2.imdecode(buf, cv2.IMREAD_COLOR)[..., ::-1]
    return np.ascontiguousarray(out)


# --------------------------------------------------------------------------
# Feature cache


def load_cache(path: Path):
    if not path.exists():
        return None
    with np.load(path, allow_pickle=False) as z:
        cache = {k: z[k] for k in z.files}
    if cache['x'].ndim == 2:  # a plain embedding archive: one clean view
        cache['x'] = cache['x'][:, None]
    return cache


def cmd_features(args):
    import cv2
    import torch

    import takeoff_embed as te

    torch.set_num_threads(args.threads)
    cv2.setNumThreads(1)
    device = args.device if args.device != 'mps' or torch.backends.mps.is_available() else 'cpu'
    items = te.discover_crops(args.crops)
    sizes = np.array([it.path.stat().st_size for it in items], dtype=np.int64)
    old = load_cache(args.output)
    views = args.views + 1
    have = {}
    if old is not None and int(old['views']) == views:
        for n, (i, k, s) in enumerate(zip(old['ids'], old['k'], old['size'])):
            have[int(i), int(k), int(s)] = n
    todo = [n for n, (it, s) in enumerate(zip(items, sizes)) if (it.clip_id, it.k, int(s)) not in have]
    t0 = time.perf_counter()
    new_x, new_q = {}, {}
    if todo:
        embedder = te.build_embedder(args.backbone, args.weights_dir, device)
        for start in range(0, len(todo), args.batch):
            chunk = todo[start:start + args.batch]
            imgs = []
            for n in chunk:
                bgr = cv2.imread(str(items[n].path), cv2.IMREAD_COLOR)
                imgs.append(None if bgr is None or bgr.size == 0 else cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            ok = [n for n, im in zip(chunk, imgs) if im is not None]
            imgs = [im for im in imgs if im is not None]
            if not imgs:
                continue
            per_view = [embedder.encode_batch(imgs, tta=True)]
            for v in range(1, views):
                aug = [augment(im, np.random.default_rng([items[n].clip_id, items[n].k, v, args.seed]))
                       for n, im in zip(ok, imgs)]
                per_view.append(embedder.encode_batch(aug, tta=False))
            stacked = np.stack(per_view, axis=1)  # crops x views x d
            for j, n in enumerate(ok):
                new_x[n] = stacked[j].astype(np.float16)
                new_q[n] = te.compute_quality(imgs[j], items[n].det_conf)
            if args.limit and len(new_x) >= args.limit:
                break
            if (start // args.batch) % 20 == 0:
                print(f'{len(new_x)}/{len(todo)} crops {time.perf_counter() - t0:.0f}s', file=sys.stderr, flush=True)
    ids, ks, ss, xs, qs = [], [], [], [], []
    for n, (it, s) in enumerate(zip(items, sizes)):
        key = (it.clip_id, it.k, int(s))
        if n in new_x:
            x, q = new_x[n], new_q[n]
        elif key in have:
            x, q = old['x'][have[key]], float(old['q'][have[key]])
        else:
            continue
        ids.append(it.clip_id)
        ks.append(it.k)
        ss.append(s)
        xs.append(x)
        qs.append(q)
    if not xs:
        raise SystemExit('no crops embedded')
    _private_save(args.output, ids=np.array(ids, dtype=np.int64), k=np.array(ks, dtype=np.int64),
                  size=np.array(ss, dtype=np.int64), x=np.stack(xs), q=np.array(qs, dtype=np.float32),
                  views=np.array(views), backbone=np.array(args.backbone))
    print(json.dumps(dict(backbone=args.backbone, crops=len(ids), clips=len(set(ids)), new=len(new_x),
                          views=views, seconds=round(time.perf_counter() - t0, 1))))


def cmd_export(args):
    cache = load_cache(args.cache)
    keep = np.isin(cache['ids'], [int(p.name) for p in args.crops.iterdir() if p.name.isdecimal()]) \
        if args.crops else np.ones(len(cache['ids']), dtype=bool)
    x = _unit(cache['x'][keep, 0].astype(np.float32))
    _private_save(args.output, ids=cache['ids'][keep], k=cache['k'][keep], x=x.astype(np.float32),
                  q=cache['q'][keep])
    print(json.dumps(dict(crops=int(keep.sum()), clips=len(set(cache['ids'][keep].tolist())))))


# --------------------------------------------------------------------------
# Training data


class Data:
    """Concatenated per-crop features of several backbones, with clip metadata."""

    def __init__(self, caches, rows, crops_dir=None, centre=True):
        clips = {c.id: c for c in rows}
        keys = None
        for cache in caches:
            k = set(zip(cache['ids'].tolist(), cache['k'].tolist()))
            keys = k if keys is None else keys & k
        if crops_dir is not None:  # only crops that still exist
            present = {int(p.name) for p in crops_dir.iterdir() if p.name.isdecimal()}
            keys = {key for key in keys if key[0] in present}
        keys = sorted(key for key in keys if key[0] in clips)
        blocks = []
        q = None
        for cache in caches:
            where = {key: n for n, key in enumerate(zip(cache['ids'].tolist(), cache['k'].tolist()))}
            rows_idx = np.array([where[key] for key in keys])
            blocks.append(_unit(cache['x'][rows_idx].astype(np.float32)))  # crops x views x d
            if q is None:
                q = cache['q'][rows_idx].astype(np.float32)
        self.ids = np.array([key[0] for key in keys], dtype=np.int64)
        self.k = np.array([key[1] for key in keys], dtype=np.int64)
        self.q = q
        self.clip = [clips[i] for i in self.ids]
        self.session = np.array([c.session for c in self.clip])
        self.day = np.array([c.day for c in self.clip])
        if centre:
            # Label-free: each session's mean clean crop per backbone is removed.
            for b in range(len(blocks)):
                for s in np.unique(self.session):
                    m = self.session == s
                    blocks[b][m] = _unit(blocks[b][m] - blocks[b][m, 0].mean(axis=0))
        # A backbone cached without augmented views repeats its clean view.
        views = max(b.shape[1] for b in blocks)
        blocks = [b if b.shape[1] == views else np.repeat(b[:, :1], views, axis=1) for b in blocks]
        self.x = np.concatenate(blocks, axis=2) / np.sqrt(len(blocks))
        self.views = self.x.shape[1]


def _classes(data, rows_mask, kind):
    labels = np.array([c.diver if c.diver is not None and c.status == 'kept' else -1 for c in data.clip])
    use = rows_mask & (labels >= 0)
    if kind == 'session':
        names = np.array([f'{s}\0{d}' for s, d in zip(data.session, labels)])
    else:
        names = labels.astype(str)
    uniq, inv = np.unique(names[use], return_inverse=True)
    y = np.full(len(labels), -1)
    y[use] = inv
    return y, len(uniq)


# --------------------------------------------------------------------------
# Head


def build_head(dim, hidden, out, dropout):
    import torch

    if not hidden:  # a linear metric
        return torch.nn.Sequential(torch.nn.Dropout(dropout), torch.nn.Linear(dim, out))
    return torch.nn.Sequential(
        torch.nn.Dropout(dropout), torch.nn.Linear(dim, hidden), torch.nn.LayerNorm(hidden),
        torch.nn.GELU(), torch.nn.Dropout(.1), torch.nn.Linear(hidden, out))


def train_head(data, train_mask, cfg, seed=0, steps=STEPS):
    """Return ``{step: state_dict}`` checkpoints."""
    import torch
    import torch.nn.functional as F

    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    y, n_classes = _classes(data, train_mask, cfg['classes'])
    idx = np.flatnonzero(y >= 0)
    by_class = defaultdict(list)
    for n in idx:
        by_class[y[n]].append(n)
    by_session = defaultdict(lambda: defaultdict(list))
    for n in idx:
        by_session[data.session[n]][y[n]].append(n)
    sessions = [s for s, g in by_session.items() if len(g) >= 2]
    session_w = np.array([sum(len(v) for v in by_session[s].values()) for s in sessions], dtype=float)
    classes = np.array(sorted(by_class))
    class_w = np.array([len(by_class[c]) for c in classes], dtype=float) ** .5
    x = torch.tensor(data.x, dtype=torch.float32)
    net = build_head(x.shape[2], cfg['hidden'], cfg['out'], cfg['dropout'])
    proto = torch.nn.Parameter(torch.randn(n_classes, cfg['out']) * .01)
    opt = torch.optim.AdamW([*net.parameters(), proto], lr=cfg['lr'], weight_decay=cfg['wd'])
    checkpoints = {}
    per_class = cfg['per_class']
    for step in range(1, max(steps) + 1):
        if cfg['classes'] == 'session' or rng.random() < cfg['session_batches']:
            s = sessions[rng.choice(len(sessions), p=session_w / session_w.sum())]
            pool = by_session[s]
            chosen = list(pool)
            if len(chosen) > cfg['p']:
                chosen = list(rng.choice(chosen, cfg['p'], replace=False))
        else:
            pool = by_class
            chosen = list(rng.choice(classes, min(cfg['p'], len(classes)), replace=False, p=class_w / class_w.sum()))
        pick = []
        for c in chosen:
            members = pool[c]
            pick += list(rng.choice(members, per_class, replace=len(members) < per_class))
        pick = np.array(pick)
        view = rng.integers(0, data.views, len(pick)) if rng.random() < cfg['aug'] else np.zeros(len(pick), int)
        xb = x[torch.tensor(pick), torch.tensor(view)]
        if cfg['noise']:
            xb = xb + cfg['noise'] * torch.randn_like(xb)
        yb = torch.tensor(y[pick])
        z = F.normalize(net(xb), dim=1)
        logits = cfg['scale'] * z @ F.normalize(proto, dim=1).T
        ce = F.cross_entropy(logits, yb, label_smoothing=cfg['smooth'], reduction='none')
        sim = z @ z.T / cfg['tau']
        eye = torch.eye(len(pick), dtype=torch.bool)
        sim = sim.masked_fill(eye, -1e9)
        logp = sim - torch.logsumexp(sim, dim=1, keepdim=True)
        pos = (yb[:, None] == yb[None, :]) & ~eye
        sup = -(logp * pos).sum(1) / pos.sum(1).clamp(min=1)
        loss = ce + cfg['supcon'] * sup
        warm = step / max(steps)
        drop = cfg['drop'] * min(1., warm / .3)
        if drop > 0:
            keep = loss.detach() <= torch.quantile(loss.detach(), 1 - drop)
            loss = loss[keep]
        opt.zero_grad()
        loss.mean().backward()
        opt.step()
        if step in steps:
            checkpoints[step] = {k: v.detach().clone() for k, v in net.state_dict().items()}
    return checkpoints


def embed(data, cfg, state):
    import torch

    net = build_head(data.x.shape[2], cfg['hidden'], cfg['out'], cfg['dropout'])
    net.load_state_dict(state)
    net.eval()
    with torch.no_grad():
        z = net(torch.tensor(data.x[:, 0], dtype=torch.float32)).numpy()
    return _unit(z.astype(np.float64))


# --------------------------------------------------------------------------
# Leave-one-date-out validation


def clip_vectors(data, z):
    out = {}
    order = np.lexsort((data.k, data.ids))
    ids = data.ids[order]
    starts = np.flatnonzero(np.r_[True, ids[1:] != ids[:-1]])
    for a, b in zip(starts, np.r_[starts[1:], len(ids)]):
        out[int(ids[a])] = _unit(z[order[a:b]].mean(axis=0))
    return out


def validate(data, vectors, day, rows):
    """Within-session LOO top-1 and history (other DEV dates) top-1 on one held date."""
    held = [c for c in rows if c.day == day and c.diver and c.status == 'kept' and c.id in vectors]
    within = [0, 0]
    for s in sorted({c.session for c in held}):
        clips = [c for c in held if c.session == s]
        if len(clips) < 3:
            continue
        v = np.stack([vectors[c.id] for c in clips])
        sim = v @ v.T
        t = np.array([c.time for c in clips])
        sim[np.abs(t[:, None] - t[None, :]) <= DUPLICATE_S] = -np.inf
        lab = np.array([c.diver for c in clips])
        within[0] += int((lab[sim.argmax(1)] == lab).sum())
        within[1] += len(clips)
    gallery = [c for c in rows if c.day != day and c.diver and c.status == 'kept' and c.id in vectors]
    history = [0, 0]
    if gallery:
        g = np.stack([vectors[c.id] for c in gallery])
        glab = np.array([c.diver for c in gallery])
        divers = np.unique(glab)
        queries = [c for c in held if c.diver in divers]
        if queries:
            sim = np.stack([vectors[c.id] for c in queries]) @ g.T
            score = np.stack([np.sort(sim[:, glab == d], axis=1)[:, -3:].mean(axis=1) for d in divers], axis=1)
            truth = np.array([c.diver for c in queries])
            history[0] += int((divers[score.argmax(axis=1)] == truth).sum())
            history[1] += len(queries)
    return within, history


DEFAULT = dict(classes='diver', hidden=512, out=128, dropout=.2, lr=1e-3, wd=5e-2, scale=20.,
               smooth=.1, supcon=1., tau=.1, drop=.15, aug=.8, noise=.01, p=12, per_class=6,
               session_batches=.5)


def cmd_train(args):
    import torch

    torch.set_num_threads(args.threads)
    os.umask(0o077)
    rows = load_rows(args.rows)
    import takeoff_bench as tb

    dev, _ = tb.split_sessions(rows)
    dev_days = sorted({r[0].day for r in dev.values()})
    dev_ids = {c.id for r in dev.values() for c in r}
    caches = [load_cache(args.feat / f'{b}.npz') for b in args.backbones]
    data = Data(caches, rows, args.crops, centre=not args.no_centre)
    if args.views is not None:
        data.x = data.x[:, :args.views + 1]
        data.views = data.x.shape[1]
    in_dev = np.isin(data.ids, list(dev_ids))
    dev_days = sorted(set(data.day[in_dev].tolist()))
    dev_rows = [c for c in rows if c.id in dev_ids]
    configs = [{**DEFAULT, 'classes': args.classes, **json.loads(c)} for c in (args.config or ['{}'])]
    report = dict(backbones=args.backbones, dev_days=len(dev_days), crops=len(data.ids),
                  dev_crops=int(in_dev.sum()), configs=[])
    # The raw part of the blend: clean concatenated features, PCA fitted on DEV crops (label-free).
    clean = data.x[:, 0].astype(np.float64)
    _, _, vt = np.linalg.svd(clean[in_dev], full_matrices=False)
    raw = _unit(clean @ vt[:RAW_DIM].T)
    raw_vectors = clip_vectors(data, raw)
    base = np.zeros(4)
    for day in dev_days:
        w, h = validate(data, raw_vectors, day, dev_rows)
        base += np.array([*w, *h])
    report['no_head'] = dict(within=round(base[0] / max(1, base[1]), 4), history=round(base[2] / max(1, base[3]), 4))
    best = None
    steps = tuple(sorted(json.loads(args.steps))) if args.steps else STEPS
    for n, cfg in enumerate(configs):
        fold_states, totals = {}, defaultdict(lambda: np.zeros(4))
        for day in dev_days:
            train_mask = in_dev & (data.day != day)
            fold_states[day] = train_head(data, train_mask, cfg, seed=args.seed, steps=steps)
            for step, state in fold_states[day].items():
                head = embed(data, cfg, state)
                for beta in BETAS:
                    vectors = clip_vectors(data, blend(raw, head, beta))
                    w, h = validate(data, vectors, day, dev_rows)
                    totals[step, beta] += np.array([*w, *h])
        scores = {f'{s}/{b}': dict(within=round(t[0] / max(1, t[1]), 4), history=round(t[2] / max(1, t[3]), 4))
                  for (s, b), t in sorted(totals.items())}
        key = max(totals, key=lambda k: (totals[k][0] / max(1, totals[k][1]) + totals[k][2] / max(1, totals[k][3]),
                                         -k[1], -k[0]))
        value = totals[key][0] / max(1, totals[key][1]) + totals[key][2] / max(1, totals[key][3])
        report['configs'].append(dict(config={k: v for k, v in cfg.items() if DEFAULT.get(k) != v},
                                      lodo=scores, chosen=f'{key[0]}/{key[1]}'))
        print(json.dumps(report['configs'][-1]), file=sys.stderr, flush=True)
        if best is None or value > best[0]:
            best = (value, n, cfg, key, fold_states)
    _, n, cfg, (step, beta), fold_states = best
    report['chosen'] = dict(config=n, step=step, beta=str(beta))
    if args.output:
        full = train_head(data, in_dev, cfg, seed=args.seed, steps=(step,))[step]
        _write_archive(args.output, data, blend(raw, embed(data, cfg, full), beta))
        folds = args.output.with_suffix('.folds')
        folds.mkdir(exist_ok=True)
        # Fold archives serve DEV sessions only (their history is DEV too).
        dev_data = _Subset(data, np.flatnonzero(in_dev))
        dev_data.q = data.q[in_dev]
        for day in dev_days:
            z = blend(raw, embed(data, cfg, fold_states[day][step]), beta)[in_dev]
            _write_archive(folds / f'{day}.npz', dev_data, z)
        (args.output.with_suffix('.json')).write_text(json.dumps(dict(report, cfg=cfg)))
    print(json.dumps(report))


RAW_DIM = 256
BETAS = (0., .5, 1., 2., math.inf)


def blend(raw, head, beta):
    """Raw features and the club head side by side; ``beta`` weighs the head (inf: head only)."""
    if math.isinf(beta):
        return head
    return _unit(np.concatenate([raw, beta * head], axis=1))


# --------------------------------------------------------------------------
# (b) Partial fine-tuning of the SigLIP 2 re-id backbone


FT_STEPS = (200, 400, 700, 1000)


class Tuner:
    """SigLIP 2 re-id with its last ``blocks`` layers, pooling head and projection trainable."""

    def __init__(self, weights_dir, device, blocks):
        import torch

        import takeoff_embed as te

        self.te, self.device = te, device
        self.emb = te.build_embedder('siglip2_reid', weights_dir, device)
        model = self.emb.model
        for prm in model.parameters():
            prm.requires_grad_(False)
        self.trainable = [*model.encoder.layers[-blocks:], model.post_layernorm, model.head]
        for module in self.trainable:
            module.train()
            for prm in module.parameters():
                prm.requires_grad_(True)
        self.emb.proj_weight = torch.nn.Parameter(self.emb.proj_weight.clone())
        self.emb.proj_bias = torch.nn.Parameter(self.emb.proj_bias.clone())
        self.initial = self.state()

    def parameters(self):
        return [p for m in self.trainable for p in m.parameters()] + [self.emb.proj_weight, self.emb.proj_bias]

    def state(self):
        return [p.detach().clone() for p in self.parameters()]

    def load(self, state):
        import torch

        with torch.no_grad():
            for p, v in zip(self.parameters(), state):
                p.copy_(v)

    def forward(self, imgs):
        import torch.nn.functional as F

        pils = [self.te._naflex_guard_pil(im) for im in imgs]
        inp = {k: v.to(self.device) for k, v in self.emb.processor(images=pils, return_tensors='pt').items()}
        with self.te._mps_autocast(self.device):
            pooled = self.emb.model(**inp).pooler_output.float()
        h = pooled * self.emb.neck_scale + self.emb.neck_shift
        return F.normalize(F.linear(h, self.emb.proj_weight, self.emb.proj_bias), dim=-1)

    def encode(self, imgs, batch=32, tta=True):
        import torch

        self.emb.model.eval()
        out = []
        with torch.no_grad():
            for i in range(0, len(imgs), batch):
                chunk = imgs[i:i + batch]
                z = self.forward(chunk)
                if tta:
                    z = z + self.forward([im[:, ::-1].copy() for im in chunk])
                out.append(z.cpu().numpy())
        for module in self.trainable:
            module.train()
        return _unit(np.concatenate(out).astype(np.float64))


def _read_crops(crops_dir, ids):
    import cv2

    import takeoff_embed as te

    items = [it for it in te.discover_crops(crops_dir) if it.clip_id in ids]
    imgs, keep, q = [], [], []
    for it in items:
        bgr = cv2.imread(str(it.path), cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            continue
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        imgs.append(rgb)
        keep.append((it.clip_id, it.k))
        q.append(te.compute_quality(rgb, it.det_conf))
    return imgs, np.array([k[0] for k in keep], dtype=np.int64), np.array([k[1] for k in keep]), np.array(q, np.float32)


def finetune_run(tuner, imgs, data, train_mask, cfg, seed, steps, evaluate=None):
    """Train from the pretrained state; ``evaluate(step)`` runs at every checkpoint."""
    import torch
    import torch.nn.functional as F

    tuner.load(tuner.initial)
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    y, n_classes = _classes(data, train_mask, cfg['classes'])
    idx = np.flatnonzero(y >= 0)
    by_class, by_session = defaultdict(list), defaultdict(lambda: defaultdict(list))
    for n in idx:
        by_class[y[n]].append(n)
        by_session[data.session[n]][y[n]].append(n)
    sessions = [s for s, g in by_session.items() if len(g) >= 2]
    session_w = np.array([sum(len(v) for v in by_session[s].values()) for s in sessions], dtype=float)
    classes = np.array(sorted(by_class))
    # Classifier initialised at the class means of the pretrained embedding.
    with torch.no_grad():
        start = tuner.encode([imgs[n] for n in idx])
    proto = np.zeros((n_classes, start.shape[1]))
    np.add.at(proto, y[idx], start)
    proto = torch.nn.Parameter(torch.tensor(_unit(proto), dtype=torch.float32, device=tuner.device))
    opt = torch.optim.AdamW([dict(params=tuner.parameters(), lr=cfg['lr']), dict(params=[proto], lr=1e-2)],
                            weight_decay=cfg['wd'])
    results = {}
    for step in range(1, max(steps) + 1):
        if rng.random() < cfg['session_batches']:
            s = sessions[rng.choice(len(sessions), p=session_w / session_w.sum())]
            pool = by_session[s]
            chosen = list(pool)
            if len(chosen) > cfg['p']:
                chosen = list(rng.choice(chosen, cfg['p'], replace=False))
        else:
            pool = by_class
            chosen = list(rng.choice(classes, min(cfg['p'], len(classes)), replace=False))
        pick = np.array([n for c in chosen for n in rng.choice(pool[c], cfg['per_class'],
                                                                replace=len(pool[c]) < cfg['per_class'])])
        batch = [augment(imgs[n], rng) for n in pick]
        z = tuner.forward(batch)
        yb = torch.tensor(y[pick], device=tuner.device)
        logits = cfg['scale'] * z @ F.normalize(proto, dim=1).T
        ce = F.cross_entropy(logits, yb, label_smoothing=cfg['smooth'], reduction='none')
        sim = z @ z.T / cfg['tau']
        eye = torch.eye(len(pick), dtype=torch.bool, device=tuner.device)
        sim = sim.masked_fill(eye, -1e9)
        logp = sim - torch.logsumexp(sim, dim=1, keepdim=True)
        pos = (yb[:, None] == yb[None, :]) & ~eye
        loss = ce + cfg['supcon'] * (-(logp * pos).sum(1) / pos.sum(1).clamp(min=1))
        drop = cfg['drop'] * min(1., step / max(steps) / .3)
        if drop > 0:
            loss = loss[loss.detach() <= torch.quantile(loss.detach(), 1 - drop)]
        opt.zero_grad()
        loss.mean().backward()
        opt.step()
        if step in steps:
            results[step] = evaluate(step) if evaluate else tuner.state()
            print(json.dumps(dict(step=step, result=results[step][0].tolist() if evaluate else None)),
                  file=sys.stderr, flush=True)
    return results


FT_DEFAULT = dict(classes='diver', blocks=2, lr=2e-5, wd=1e-2, scale=20., smooth=.1, supcon=1., tau=.1,
                  drop=.15, p=8, per_class=4, session_batches=.5)


def cmd_finetune(args):
    import torch

    torch.set_num_threads(args.threads)
    rows = load_rows(args.rows)
    import takeoff_bench as tb

    dev, _ = tb.split_sessions(rows)
    dev_ids = {c.id for r in dev.values() for c in r}
    known = {c.id for c in rows}
    imgs, ids, ks, q = _read_crops(args.crops, known)
    data = Data([dict(ids=ids, k=ks, x=np.zeros((len(ids), 1, 1), np.float32), q=q)], rows, centre=False)
    order = {key: n for n, key in enumerate(zip(ids.tolist(), ks.tolist()))}
    imgs = [imgs[order[key]] for key in zip(data.ids.tolist(), data.k.tolist())]
    in_dev = np.isin(data.ids, list(dev_ids))
    dev_days = sorted(set(data.day[in_dev].tolist()))
    blocks = [dev_days[b::args.blocks] for b in range(args.blocks)]
    cfg = {**FT_DEFAULT, 'classes': args.classes, **json.loads(args.config or '{}')}
    device = args.device if args.device != 'mps' or torch.backends.mps.is_available() else 'cpu'
    tuner = Tuner(args.weights_dir, device, cfg['blocks'])
    dev_rows = [c for c in rows if c.id in dev_ids]
    steps = tuple(sorted(json.loads(args.steps))) if args.steps else FT_STEPS
    report = dict(crops=len(data.ids), dev_crops=int(in_dev.sum()), blocks=len(blocks), cfg=cfg, folds=[])
    totals, fold_states = defaultdict(lambda: np.zeros(4)), {}
    rank = np.zeros(len(data.ids), dtype=int)  # 0 = last crop of its clip
    for i in np.unique(data.ids):
        m = np.flatnonzero(data.ids == i)
        rank[m[np.argsort(-data.k[m])]] = np.arange(len(m))
    last3 = rank < 3

    for b, held in enumerate(blocks):
        look = np.isin(data.day, held) & in_dev

        def evaluate(step, held=held, look=look):
            sub = np.flatnonzero(look)
            vectors = clip_vectors(_Subset(data, sub), tuner.encode([imgs[n] for n in sub]))
            # History gallery: the other DEV days by the same model, last three crops, no flip.
            other = np.flatnonzero(in_dev & ~look & last3)
            vectors.update(clip_vectors(_Subset(data, other), tuner.encode([imgs[n] for n in other], tta=False)))
            total = np.zeros(4)
            for day in held:
                w, h = validate(data, vectors, day, [c for c in dev_rows if c.day == day or c.day not in held])
                total += np.array([*w, *h])
            return total, tuner.state()

        if args.base_only:
            total, _ = evaluate(0)
            totals[0] += total
            continue
        out = finetune_run(tuner, imgs, data, in_dev & ~look, cfg, args.seed, steps, evaluate)
        fold_states[b] = {}
        for step, (total, state) in out.items():
            totals[step] += total
            fold_states[b][step] = state
    scores = {s: dict(within=round(t[0] / max(1, t[1]), 4), history=round(t[2] / max(1, t[3]), 4),
                      n=[int(t[1]), int(t[3])]) for s, t in sorted(totals.items())}
    report['lodo_blocks'] = scores
    print(json.dumps(report), flush=True)
    if args.base_only or not args.output:
        return
    step = max(scores, key=lambda s: (scores[s]['within'] + scores[s]['history'], -s))
    report['chosen_step'] = step
    folds = args.output.with_suffix('.folds')
    folds.mkdir(parents=True, exist_ok=True)
    # Fold archives serve DEV sessions only (their history is DEV too).
    dev_rows_idx = np.flatnonzero(in_dev)
    dev_data = _Subset(data, dev_rows_idx)
    dev_data.q = data.q[dev_rows_idx]
    for b, held in enumerate(blocks):
        tuner.load(fold_states[b][step])
        z = tuner.encode([imgs[n] for n in dev_rows_idx])
        for day in held:
            _write_archive(folds / f'{day}.npz', dev_data, z)
    fold_states.clear()
    full = finetune_run(tuner, imgs, data, in_dev, cfg, args.seed, (step,))
    tuner.load(full[step])
    _write_archive(args.output, data, tuner.encode(imgs))
    args.output.with_suffix('.json').write_text(json.dumps(report))
    print(json.dumps(dict(chosen_step=step)))


class _Subset:
    def __init__(self, data, rows):
        self.ids, self.k = data.ids[rows], data.k[rows]


def _write_archive(path, data, z):
    _private_save(path, ids=data.ids, k=data.k, x=z.astype(np.float32), q=data.q)


# --------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('features')
    f.add_argument('--crops', type=Path, required=True)
    f.add_argument('--backbone', required=True)
    f.add_argument('--output', type=Path, required=True)
    f.add_argument('--views', type=int, default=3)
    f.add_argument('--batch', type=int, default=16)
    f.add_argument('--device', default='mps')
    f.add_argument('--threads', type=int, default=3)
    f.add_argument('--seed', type=int, default=0)
    f.add_argument('--limit', type=int, help='embed at most this many new crops (timing)')
    f.add_argument('--weights-dir', type=Path, default=Path.home() / '.cache' / 'diver-id-models')
    e = sub.add_parser('export')
    e.add_argument('--cache', type=Path, required=True)
    e.add_argument('--crops', type=Path)
    e.add_argument('--output', type=Path, required=True)
    t = sub.add_parser('train')
    t.add_argument('--rows', type=Path, required=True)
    t.add_argument('--feat', type=Path, required=True)
    t.add_argument('--backbones', nargs='+', required=True)
    t.add_argument('--crops', type=Path, help='only clips whose crop folder exists')
    t.add_argument('--classes', choices=('diver', 'session'), default='diver')
    t.add_argument('--config', nargs='*', help='JSON overrides, one configuration each')
    t.add_argument('--views', type=int, help='use only the first N augmented views')
    t.add_argument('--steps', help='JSON list of checkpoint steps')
    t.add_argument('--no-centre', action='store_true')
    t.add_argument('--output', type=Path)
    t.add_argument('--seed', type=int, default=0)
    t.add_argument('--threads', type=int, default=3)
    b = sub.add_parser('finetune')
    b.add_argument('--rows', type=Path, required=True)
    b.add_argument('--crops', type=Path, required=True)
    b.add_argument('--classes', choices=('diver', 'session'), default='diver')
    b.add_argument('--config', help='JSON overrides')
    b.add_argument('--steps', help='JSON list of checkpoint steps')
    b.add_argument('--blocks', type=int, default=3, help='DEV date blocks for out-of-fold models')
    b.add_argument('--base-only', action='store_true', help='validate the pretrained backbone only')
    b.add_argument('--device', default='mps')
    b.add_argument('--weights-dir', type=Path, default=Path.home() / '.cache' / 'diver-id-models')
    b.add_argument('--output', type=Path)
    b.add_argument('--seed', type=int, default=0)
    b.add_argument('--threads', type=int, default=3)
    args = parser.parse_args(argv)
    os.umask(0o077)
    {'features': cmd_features, 'export': cmd_export, 'train': cmd_train,
     'finetune': cmd_finetune}[args.cmd](args)


if __name__ == '__main__':
    main()
