"""Synthetic fixtures only. No app, network, weights or private media needed."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import automatic_review as review
import virtual_diver as profiles
from review_folders import export_folders


def clip(i, diver, day='2025-01-01', status='kept'):
    version = dict(etag='test', id=i, revision=0, video_id=1,
                   start_s=1., end_s=6., detection_s=4.)
    return review.Clip(i, 1, day, day, i * 10, status, diver, day, version)


def fixture():
    refs = [clip(i, 1+i % 4) for i in range(24)]
    features = {c.id: np.tile(np.eye(4)[c.diver-1], 4) for c in refs}
    return refs, features


def test_strict_day_ignores_later_backfill_and_other_camera_in_same_session():
    day = '2025-01-02'
    rows = [clip(1, 1), replace(clip(2, 1), reviewed=day), replace(clip(3, 1), reviewed=''),
            replace(clip(4, 1), session=day), clip(5, 1, day), clip(6, None, day, 'rejected'),
            clip(7, None, day, 'pending'), clip(8, 1, '2025-01-03')]
    refs, test = review.split_day(rows, day, 0, strict=True)
    assert [c.id for c in refs] == [1]
    assert [c.id for c in test] == [5, 6]


def test_profile_search_independent_of_target_label_and_day_boundaries():
    refs, vectors = fixture()
    query = clip(50, 2, '2025-01-02')
    vectors[50] = vectors[1]
    hits, ranking = profiles.search(refs, [query], vectors, historical=True)
    assert hits[50].accept and hits[50].diver == 2
    assert ranking[2][0][1] == 50
    hidden = replace(query, status='pending', diver=None)
    assert profiles.search(refs, [hidden], vectors, historical=True) == (hits, ranking)
    assert review.historical_search(refs+[hidden], [hidden], vectors, {50: vectors[1]}) == ranking
    with pytest.raises(ValueError, match='Historical'):
        profiles.search(refs, [replace(query, day=refs[0].day)], vectors, historical=True)
    with pytest.raises(ValueError, match='Mixing'):
        profiles.search(refs, [replace(query, video=2)], vectors)
    with pytest.raises(ValueError, match='own profile'):
        profiles.search(refs, refs[:1], vectors)


def test_open_set_refits_without_target_and_counts_abstentions(monkeypatch):
    refs, vectors = fixture()
    # A formerly represented diver looks identical to a remaining competitor.
    queries = [clip(50, 1), clip(51, 2), clip(52, 5), clip(53, None, status='rejected'), clip(54, 6)]
    refs.append(clip(24, 6))
    vectors.update({50: vectors[1], 52: vectors[1], 53: vectors[1]})
    fits = []
    fit_profiles = profiles.fit_profiles

    def observe(x, y, z):
        fits.append(set(y.tolist()))
        return fit_profiles(x, y, z)

    monkeypatch.setattr(profiles, 'fit_profiles', observe)
    result = profiles.benchmark_splits([(refs, queries)], vectors)
    assert fits[:6] == [{1, 2, 3, 4}] * 6
    assert fits[6:] == [{2, 3, 4}] * 6
    assert result['withheld']['total'] == 2
    assert result['withheld']['scored'] == result['withheld']['assigned'] == 1
    assert result['withheld']['assigned_rate'] == .5
    assert result['withheld']['assigned_given_score'] == 1
    assert result['rejected']['assigned'] == result['unseen']['assigned'] == 1
    assert result['no_reference_features']['total'] == 1
    assert result['no_reference_features']['assigned_given_score'] is None
    assert result['kept'] == 4 and result['wrong'] == 3 and result['recall'] == 0


def test_missing_preview_cannot_fall_back_to_library_or_count_as_success():
    refs, vectors = fixture()
    vectors[80] = vectors[1]
    result = profiles.benchmark_splits([(refs, [clip(80, 2)])], vectors, query_vectors={})
    assert result['kept'] == result['withheld']['total'] == 1
    assert result['scored'] == result['top_three_correct'] == result['with_features'] == 0
    assert result['precision'] is None
    assert result['recall'] == 0


def test_calibration_keeps_tied_scores_and_never_accepts_on_missing_cutoff():
    prediction = review.Decision(1, .9, .4, True, 4, (1, 2, 3))
    scores = dict.fromkeys(range(21), prediction)
    truth = dict.fromkeys(scores, 1)
    assert review.calibrate(scores, truth) == .75
    truth[20] = 2
    assert review.calibrate(scores, truth) is None
    result = review.summary([clip(0, 2)], scores, None, {0: 'represented'})
    assert result['assigned'] == result['first_correct'] == 0
    assert result['top_three_correct'] == 1


def test_track_observation_requires_matching_window_and_version(tmp_path):
    c = clip(1, 1)
    path = tmp_path / 'obs.json'
    for meta in (dict(c.version, revision=1), {}, dict(c.version, detection_s=None), c.version):
        path.write_text(json.dumps([dict(id=1, video=1, candidate=json.dumps(meta),
                                         features=json.dumps([0.]*133))]))
        assert (1 in review.read_tracks(path, [c])) == (meta == c.version)


def test_local_export_rechecks_snapshot_and_skips_changed_or_skipped_clips(tmp_path):
    now = datetime.now(timezone.utc)
    rows = [clip(i, None, status='pending') for i in range(3)]
    snapshot = dict(version=1, mode='shadow', expires_at=(now+timedelta(days=1)).isoformat(),
                    groups={'1': [c.version for c in rows]}, review=[])
    rows[1] = replace(rows[1], skipped=True)
    rows[2] = replace(rows[2], version=dict(rows[2].version, etag='new'))
    source = tmp_path / '0-1000-6000-v3.mp4'
    source.write_bytes(b'fixture')
    out = tmp_path / 'output'
    assert export_folders(snapshot, rows, tmp_path, out, now) == {'grouped': 1, 'stale': 2}
    assert (out / 'provisional-1/0.mp4').read_bytes() == source.read_bytes()
    with pytest.raises(ValueError, match='expired'):
        export_folders(snapshot, rows, tmp_path, out, now+timedelta(days=2))
    snapshot['review'].append(rows[0].version)
    with pytest.raises(ValueError, match='two groups'):
        export_folders(snapshot, rows, tmp_path, out, now)


def test_reverse_search_counts_known_and_absent_profiles_once_per_batch():
    refs, vectors = fixture()
    vectors[50] = vectors[1]
    queries = [clip(50, 1), clip(51, 1), clip(52, 5)]
    report = profiles.benchmark_splits([(refs, []), (refs, queries)], vectors)
    assert report['search'] == dict(present=1, absent=3, absent_assigned=1, new_divers=1,
                                    ranked=1, first=1, top_three=1)
    assert report['correct'] == report['first_correct'] == 0
