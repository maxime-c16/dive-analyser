import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from automatic_review import load_rows
import takeoff_train as tt
from test_takeoff_bench import _ids_in, synthetic, write


def test_augment_is_deterministic_and_keeps_a_person_shape():
    pytest.importorskip('cv2')
    rgb = np.random.default_rng(0).integers(0, 255, (120, 40, 3), dtype=np.uint8)
    a = tt.augment(rgb, np.random.default_rng(5))
    b = tt.augment(rgb, np.random.default_rng(5))
    assert np.array_equal(a, b) and a.dtype == np.uint8
    assert 60 <= a.shape[0] <= 120 and a.shape[1] <= 40 and a.shape[2] == 3


def _caches(archive, backbones=2, views=3, seed=0):
    rng = np.random.default_rng(seed)
    out = []
    for b in range(backbones):
        x = archive['x'][:, ::(1 if b == 0 else -1)]
        stack = np.stack([x] + [x + .1 * rng.normal(size=x.shape) for _ in range(views - 1)], axis=1)
        out.append(dict(ids=archive['ids'], k=archive['k'], x=stack.astype(np.float16), q=archive['q']))
    return out


def test_data_centres_sessions_and_concatenates(tmp_path):
    rows, archive = synthetic(days=4, seed=1, persist=True)
    path, _ = write(tmp_path, rows, archive)
    data = tt.Data(_caches(archive), load_rows(path))
    assert data.x.shape == (len(archive['ids']), 3, 32)
    for s in np.unique(data.session):
        m = data.session == s
        assert np.abs(data.x[m, 0].mean(axis=0)).max() < .1


def test_train_writes_out_of_fold_archives(tmp_path, capsys):
    pytest.importorskip('torch')
    rows, archive = synthetic(days=7, seed=2, persist=True, noise=.6)
    path, _ = write(tmp_path, rows, archive)
    feat = tmp_path / 'feat'
    feat.mkdir()
    for name, cache in zip(('a', 'b'), _caches(archive)):
        np.savez(feat / f'{name}.npz', **cache)
    output = tmp_path / 'emb' / 'club.npz'
    tt.main(['train', '--rows', str(path), '--feat', str(feat), '--backbones', 'a', 'b', '--steps', '[20, 40]',
             '--config', '{}', '{"classes": "session"}', '--output', str(output)])
    report = json.loads(capsys.readouterr().out)
    assert not _ids_in(report)
    assert report['dev_days'] == 4 and len(report['configs']) == 2
    assert {k.split('/')[0] for k in report['configs'][0]['lodo']} == {'20', '40'}
    with np.load(output) as z:
        assert z['x'].shape[0] == len(archive['ids'])
        assert np.allclose(np.linalg.norm(z['x'], axis=1), 1, atol=1e-4)
    folds = sorted(p.stem for p in output.with_suffix('.folds').glob('*.npz'))
    assert folds == ['2026-01-01', '2026-01-02', '2026-01-03', '2026-01-04']
    dev = {int(r['id']) for r in rows if r['recorded_at'] < '2026-01-05'}
    with np.load(output.with_suffix('.folds') / '2026-01-01.npz') as z, np.load(output) as full:
        assert set(z['ids'].tolist()) <= dev and len(z['ids']) < len(full['ids'])
        assert z['x'].shape[1] == full['x'].shape[1]
    assert report['chosen']['beta'] in {'0.0', '0.5', '1.0', '2.0', 'inf'}
