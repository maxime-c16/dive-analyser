from dataclasses import replace
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adaptive_review import enroll, evaluate, predict
from automatic_review import Clip
from track_gallery import follow


def dataset():
    rows = [Clip(i, 1, '2026-01-01', 's', 10*i, 'kept', i % 4 + 1, '2026-01-01', {})
            for i in range(32)]
    vectors = {c.id: np.tile(np.eye(4)[c.diver-1], 31)[:123] for c in rows}
    return rows, vectors


def test_blind_enrollment_and_search():
    rows, vectors = dataset()
    hidden = [replace(c, status='pending', diver=None) for c in rows]
    selected = enroll(rows, vectors, 4)
    assert [c.id for c in selected] == [c.id for c in enroll(hidden, vectors, 4)]
    assert len({c.diver for c in selected}) == 4
    hits = predict(rows[:16], rows[16:], vectors)
    assert hits == predict(rows[:16], hidden[16:], vectors)
    assert all(hits[c.id].accept and hits[c.id].diver == c.diver for c in rows[16:])


def test_open_set_and_missing_tracks():
    rows, vectors = dataset()
    del vectors[31]
    report = evaluate([([], rows)], vectors, .5, local=True, diverse=False)
    assert report['correct'] == report['scored'] == 15
    assert report['kept'] == 16 and report['withheld']['assigned'] == 0
    assert report['withheld']['scored'] == 15


def test_gap_interpolation_and_stationary_background():
    frames = [np.zeros((100, 100, 3), dtype=np.uint8) for _ in range(10)]
    path = [(i, 20, i*5, 10, 10, .25, (i+1)/20) for i in (3, 4, 6, 7)]
    dense = follow(frames, path)
    assert [p[0] for p in dense] == [3, 4, 5, 6, 7]
    assert dense[2][2] == 25
    assert follow(frames, []) == []


def test_enrollment_queue_excludes_skipped_and_never_uses_labels():
    from adaptive_review import enrollment_queue
    rows, vectors = dataset()
    pending = [replace(c, status='pending', diver=None, skipped=c.id == 0,
                       version={'id': c.id, 'etag': 'example'}) for c in rows]
    picks = enrollment_queue(pending, vectors, 4)
    assert len(picks) == 4 and len({p['id'] for p in picks}) == 4
    assert all(p['id'] and 'diver' not in p for p in picks)
    assert not enrollment_queue(rows, vectors, 4)
