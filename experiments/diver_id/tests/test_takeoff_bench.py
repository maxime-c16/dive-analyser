import csv
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from automatic_review import Clip, load_rows
import takeoff_bench as tb

COLUMNS = ('id,video,session,recorded_at,t,end_s,cut_revision,cut_start,cut_end,hit,diver,'
           'triage_status,reject_reason,triaged_at,skipped_at,etag').split(',')


def synthetic(days=7, divers=4, rounds=8, dim=16, crops=2, noise=.35, seed=0, persist=False):
    """Sessions of rotating divers. Swimsuits change per day; lighting shifts per day.

    Returns CSV rows and an archive ``{ids, k, x, q}``. Every session has two
    rejected detections with random appearance, one kept clip without crops,
    and one diver who only arrives in the second half.
    """
    rng = np.random.default_rng(seed)
    rows, ids, ks, xs = [], [], [], []
    clip = 1000
    for day in range(days):
        date = f'2026-01-{day + 1:02d}'
        light = rng.normal(size=dim) * 1.5
        if not persist or day == 0:
            suits = rng.normal(size=(divers + 1, dim))
        for turn in range(rounds):
            for person in range(divers + 1):
                if person == divers and turn < rounds // 2:
                    continue
                clip += 1
                t = 30. + 60 * (turn * (divers + 1) + person) + rng.uniform(-5, 5)
                rows.append(dict(id=clip, video=day + 1, session=day + 1, recorded_at=f'{date}T10:00:00',
                                 t=t - 1, end_s=t + 3, cut_revision=0, cut_start='', cut_end='',
                                 hit=t, diver=person + 1 if persist else 100 * (day % 3) + person + 1,
                                 triage_status='kept',
                                 reject_reason='', triaged_at=f'{date}T12:00:00', skipped_at='',
                                 etag='e'))
                if person == 0 and turn == rounds - 1:
                    continue  # no subject found in the crops
                for k in range(crops):
                    ids.append(clip)
                    ks.append(k)
                    xs.append(suits[person] + light + rng.normal(scale=noise, size=dim))
        for n in range(2):
            clip += 1
            t = 60. * (n * 7 + 3) + 17
            rows.append(dict(id=clip, video=day + 1, session=day + 1, recorded_at=f'{date}T10:00:00',
                             t=t - 1, end_s=t + 3, cut_revision=0, cut_start='', cut_end='', hit=t,
                             diver='', triage_status='rejected', reject_reason='other',
                             triaged_at=f'{date}T12:00:00', skipped_at='', etag='e'))
            ids.append(clip)
            ks.append(0)
            xs.append(rng.normal(size=dim) * 2 + light)
    x = np.asarray(xs, dtype=np.float32)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    return rows, dict(ids=np.asarray(ids, dtype=np.int64), k=np.asarray(ks), x=x,
                      q=np.ones(len(ids), dtype=np.float32))


def write(tmp_path, rows, archive, name='syn'):
    path = tmp_path / 'rows.csv'
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    emb = tmp_path / f'{name}.npz'
    np.savez(emb, **archive)
    return path, emb


def clip(i, t, diver, status='kept', video=1):
    return Clip(i, video, '2026-01-01', 's1', t, status, diver, '2026-01-01', {})


def test_wilson_and_threshold():
    assert tb.wilson(0, 0) is None
    assert tb.wilson(99, 100) == pytest.approx(.9455, abs=1e-3)
    prob = np.array([.99, .98, .97, .5, .4])
    right = np.array([1, 1, 1, 0, 1], dtype=bool)
    w = np.ones(5)
    assert tb.choose_threshold(prob, right, w, .99, minimum=1) == pytest.approx(.97)
    assert tb.choose_threshold(prob, right, w, .8, minimum=1) == pytest.approx(.4)
    assert tb.choose_threshold(prob, right, w, .99, minimum=4) == np.inf


def test_load_archive_orders_crops_and_drops_bad_rows(tmp_path):
    x = np.eye(4, dtype=np.float32)
    x[2, 0] = np.nan
    path = tmp_path / 'a.npz'
    np.savez(path, ids=np.array([7, 7, 8, 7]), k=np.array([2, 0, 0, 1]), x=x)
    archive = tb.load_archive(path)
    assert set(archive) == {7}
    crops, weights = archive[7]
    assert np.allclose(crops, np.eye(4)[[1, 3, 0]]) and np.allclose(weights, 1)


def test_reveal_rules_duplicates_and_hidden():
    cases = [clip(i, 60. * i, 1 + i % 3) for i in range(12)]
    cases.append(clip(99, 60. * 4 + 1, 2, video=2))  # second view of clip 4
    cases.append(clip(98, 60. * 7 + 30, None, 'rejected'))
    episodes = tb.episodes_for(cases, seeds=2)
    by = {e.family: e for e in episodes}
    assert [r.id for r in by['k1'].refs] == [0, 1, 2]
    assert [r.id for r in by['k2'].refs] == [0, 1, 2, 3, 4, 5]
    assert 99 not in {q.id for q in by['k2'].queries}  # duplicate of a confirmation
    assert 99 in {q.id for q in by['k1'].queries}
    assert 98 in {q.id for q in by['k3'].queries}
    for e in episodes:
        assert not {r.id for r in e.refs} & {q.id for q in e.queries}
        assert all(r.status == 'kept' and r.diver for r in e.refs)
    hidden = [e for e in episodes if e.family == 'hidden-k3']
    assert {e.hidden for e in hidden} == {1, 2, 3}
    for e in hidden:
        assert e.hidden not in {r.diver for r in e.refs}
        assert {q.diver for q in e.queries} == {e.hidden}
    assert sum(e.family == 'random50' for e in episodes) == 2


def test_scores_never_read_query_labels():
    rows, archive = synthetic(days=1, seed=3)
    ids = archive['ids']
    store = {int(i): (archive['x'][ids == i].astype(float), np.ones((ids == i).sum()))
             for i in np.unique(ids)}
    cases = sorted([clip(r['id'], r['hit'], r['diver'] or None, r['triage_status'])
                    for r in rows], key=lambda c: c.time)
    episode = next(e for e in tb.episodes_for(cases, 1) if e.family == 'chrono50')
    blind = replace(episode, queries=tuple(replace(q, diver=None, status='pending')
                                           for q in episode.queries))
    for agg, refine in (('knn', False), ('centroid', False), ('maxmean', False), ('knn', True)):
        model = tb.Model('m', ('a',), 'single', 'centred', agg, refine)
        fits = {'a': ({'f': tb.Transform('centred', store)}, {})}
        view = tb.SessionView(model, fits, 'f', [c.id for c in cases], {'a': store})
        roster, a = tb.visual_scores(view, episode, model)
        _, b = tb.visual_scores(view, blind, model)
        assert np.array_equal(a, b, equal_nan=True) and roster
        assert np.isnan(a).all(axis=1).sum() == sum(q.id not in store for q in episode.queries)


def test_maxmean_matches_cosine_for_single_crop():
    store = {i: (np.eye(3)[[i]].astype(float) * .6 + .8 / np.sqrt(3), np.ones(1)) for i in range(3)}
    store = {i: (tb._unit(x), w) for i, (x, w) in store.items()}
    model = tb.Model('m', ('a',), 'single', 'raw', 'maxmean')
    fits = {'a': ({'f': tb.Transform('raw', store)}, {})}
    view = tb.SessionView(model, fits, 'f', [0, 1, 2], {'a': store})
    _, v, pair = view.parts[0]
    assert np.allclose(pair, v @ v.T)


def test_clustering_cost_counts_missing_and_impure():
    store = {i: (np.eye(4)[[i % 2]].astype(float), np.ones(1)) for i in range(8)}
    model = tb.Model('m', ('a',), 'single', 'raw', 'knn')
    fits = {'a': ({'f': tb.Transform('raw', store)}, {})}
    rows = [clip(i, 60. * i, 1 + i % 2) for i in range(8)] + [clip(50, 999., 3)]
    view = tb.SessionView(model, fits, 'f', [c.id for c in rows], {'a': store})
    result = tb.cluster_session(view, rows, .5)
    assert result == dict(clips=9, divers=3, clusters=2, impure=0, missing=1, taps=3, ari=1.0,
                          one_bucket_taps=6)
    rows[0] = clip(0, 0., 2)  # one mislabeled-by-cluster member
    assert tb.cluster_session(view, rows, .5)['impure'] == 1


def test_split_keeps_last_three_dates_for_test(tmp_path):
    rows, archive = synthetic(days=6)
    path, _ = write(tmp_path, rows, archive)
    dev, test = tb.split_sessions(load_rows(path))
    assert {r[0].day for r in test.values()} == {'2026-01-04', '2026-01-05', '2026-01-06'}
    assert {r[0].day for r in dev.values()} == {'2026-01-01', '2026-01-02', '2026-01-03'}


def _ids_in(value):
    if isinstance(value, dict):
        return 'id' in value or any(_ids_in(v) for v in value.values())
    if isinstance(value, list):
        return any(_ids_in(v) for v in value)
    return False


def test_cli_end_to_end_on_separable_data(tmp_path, capsys):
    rows, archive = synthetic(days=7, seed=1)
    path, emb = write(tmp_path, rows, archive)
    _, other = write(tmp_path, rows, dict(archive, x=archive['x'][:, ::-1].copy()), 'flip')
    output = tmp_path / 'private.json'
    report = tb.main(['--rows', str(path), '--emb', str(emb), str(other), '--seeds', '2',
                      '--no-head', '--output', str(output),
                      '--models', 'syn:raw-knn', 'syn:wccn-knn', 'syn:wccn-knn-refine',
                      'sum:wccn-knn', 'concat:wccn-knn'])
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(json.dumps(report))
    assert not _ids_in(printed)
    assert json.loads(output.read_text())['predictions']['syn:wccn-knn']['visual']
    assert set(printed['models']) == {'syn:raw-knn', 'syn:wccn-knn', 'syn:wccn-knn-refine',
                                      'sum:wccn-knn', 'concat:wccn-knn'}
    model = printed['models']['syn:wccn-knn']['visual']
    ranking = model['ranking']['test']
    # Every kept query counts, including the clip without crops.
    assert ranking['k3']['missing'] >= 3
    assert ranking['k3']['top1'] > .85
    assert ranking['chrono50']['unseen_diver'] > 0
    d = model['decisions']['0.97']
    assert d['threshold'] is not None
    assert d['test']['all']['precision'] >= .9
    open_set = d['test']['open_set']
    # A false detection that is assigned counts against precision.
    assert open_set['rejects']['false_accepts'] == d['test']['all']['rejects_assigned']
    assert d['test']['all']['correct'] <= d['test']['all']['assigned'] - open_set['rejects']['false_accepts']
    assert open_set['rejects']['scored'] > 0
    assert sum(h['trials'] for h in open_set['hidden'].values()) > 0
    cluster = printed['models']['syn:wccn-knn']['clustering']['test']
    assert cluster['purity'] > .9 and cluster['taps'] < cluster['taps_naming_every_clip']


def test_rotation_fusion_variant(tmp_path):
    rows, archive = synthetic(days=6, divers=3, rounds=6, noise=.9, seed=2)
    path, emb = write(tmp_path, rows, archive)
    report = tb.main(['--rows', str(path), '--emb', str(emb), '--seeds', '1', '--no-head',
                      '--rotation', '--models', 'syn:centred-knn'])
    result = report['models']['syn:centred-knn']
    assert result['fusion']['fusion']['rotation_weight'] >= 0
    assert result['visual']['fusion']['rotation_weight'] == 0
    assert 'k1' in result['fusion']['ranking']['test']


def test_head_checkpoints_and_transform():
    pytest.importorskip('torch')
    rng = np.random.default_rng(0)
    crops = [(tb._unit(rng.normal(size=8) + 3 * np.eye(8)[d]), ('s', d), s)
             for s in ('a', 'b') for d in range(3) for _ in range(6)]
    heads = tb.train_head(crops, steps=(5, 10), batch=16)
    assert set(heads) == {5, 10}
    assert heads[10](np.ones((2, 8))).shape == (2, 8)
    hidden = tb.train_head(crops, hidden=16, steps=(5,), batch=16)
    assert hidden[5](np.ones((1, 8))).shape == (1, 8)


def test_history_episodes_use_earlier_dates_only():
    cases = {}
    for day in range(3):
        date = f'2026-01-0{day + 1}'
        cases[f's{day}'] = [Clip(100 * day + i, day, date, f's{day}', 1e5 * day + 60. * i,
                                 'kept', 1 + i % 3, date, {}) for i in range(9)]
        cases[f's{day}'].append(Clip(100 * day + 50, day, date, f's{day}', 1e5 * day + 33., 'rejected',
                                     None, date, {}))
    result = tb.history_episodes(cases)
    assert 's0' not in result
    for s, episodes in result.items():
        day = cases[s][0].day
        for e in episodes:
            assert not {r.id for r in e.refs} & {q.id for q in e.queries}
            same_day = [r for r in e.refs if r.day == day]
            assert all(r.day <= day for r in e.refs)
            if e.family == 'g0':
                assert not same_day and len(e.queries) == 10
            elif e.family.startswith('g'):
                k = int(e.family[1:])
                assert max(Counter(r.diver for r in same_day).values()) == k
            else:
                assert e.family == 'hidden-g0' and e.hidden not in {r.diver for r in e.refs}
                assert {q.diver for q in e.queries} == {e.hidden}
    assert {r.day for e in result['s2'] if e.family == 'g0' for r in e.refs} == {'2026-01-01', '2026-01-02'}


def test_anchor_pool_drops_crops_unlike_the_last_two():
    rng = np.random.default_rng(0)
    archive = {}
    for i in range(40):
        person = tb._unit(rng.normal(size=8))
        crops = [tb._unit(person + .1 * rng.normal(size=8)) for _ in range(4)]
        if i == 0:
            crops[0] = tb._unit(-person)  # a different person early in the track
        archive[i] = (np.stack(crops), np.ones(4))
    pooled, info = tb.anchor_pool(archive)
    assert len(pooled[0][0]) == 3 and info['dropped'] >= 1
    assert sum(len(x) for x, _ in pooled.values()) >= 150


def test_side_scores_prefer_the_board_of_the_reference():
    refs = (clip(1, 0., 1), clip(2, 60., 2))
    episode = tb.Episode('k1', 's1', '2026-01-01', refs, (clip(3, 120., None, 'rejected'),))
    side = {1: np.zeros(3), 2: np.full(3, 3.), 3: np.full(3, .2)}
    p, has = tb.side_scores(episode, side, [1, 2])
    assert has[0] and p[0, 0] > .9
    p, has = tb.side_scores(episode, {}, [1, 2])
    assert not has.any() and np.allclose(p, .5)


def test_cli_history_side_folds_and_noise(tmp_path):
    rows, archive = synthetic(days=7, seed=4, persist=True, crops=3)
    path, emb = write(tmp_path, rows, archive)
    folds = emb.with_suffix('.folds')
    folds.mkdir()
    for day in range(1, 5):
        np.savez(folds / f'2026-01-0{day}.npz', **archive)
    index = tmp_path / 'index-0.jsonl'
    with index.open('w') as out:
        for r in rows:
            person = (int(r['diver']) - 1) % 10 if r['diver'] else 7
            out.write(json.dumps(dict(id=r['id'], n=2, feet=[.1 * person, .5], height=.05 + .01 * person)) + '\n')
    report = tb.main(['--rows', str(path), '--emb', str(emb), '--seeds', '1', '--no-head', '--history',
                      '--rotation', '--side', str(index), '--pool', 'anchor', '--models', 'syn:centred-knn'])
    assert not _ids_in(report)
    assert report['data']['fold_archives'] == {'syn': 4} and report['data']['side_clips'] > 0
    result = report['models']['syn:centred-knn']
    history = result['history']['visual']
    assert history['ranking']['test']['g0']['top1'] > .8
    assert history['ranking']['test']['g3']['queries'] < history['ranking']['test']['g0']['queries']
    assert 'g0' in history['decisions']['0.99']['test'] and 'g0' in history['decisions']['0.99']['test']['open_set']['hidden']
    assert {'visual', 'fusion', 'side', 'fusion_side'} <= set(result)
    assert result['side']['fusion']['side_weight'] >= 0
    board = report['leaderboard']['syn:centred-knn/side']
    assert board['g0_top1'] is not None and len(board['g0_d99']) == 3
    noise = result['noise_ceiling']
    assert noise['k3']['errors'] + noise['k3']['correct'] > 0 and 'tau50' in noise['taus']


def test_rotation_cache_gives_the_same_report(tmp_path):
    rows, archive = synthetic(days=5, divers=3, rounds=5, noise=.9, seed=5)
    path, emb = write(tmp_path, rows, archive)
    cache = tmp_path / 'rotation.pkl'
    argv = ['--rows', str(path), '--emb', str(emb), '--seeds', '1', '--no-head', '--rotation',
            '--history', '--models', 'syn:centred-knn', '--rotation-cache', str(cache)]
    first = tb.main(argv)
    assert cache.exists()
    assert tb.main(argv) == first
