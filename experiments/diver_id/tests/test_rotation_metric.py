"""Synthetic tests for session rotation timing metric. No private inputs."""
from dataclasses import replace
import math
from pathlib import Path
import random
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from automatic_review import Clip
from replay import rank_temporal
from rotation_metric import scores


def make_clip(
    cid: int,
    t: float,
    diver: int | None,
    *,
    status: str = "kept",
    session: str = "s1",
    video: int = 1,
    day: str = "2026-01-01",
    reviewed: str = "2026-01-01",
    skipped: bool = False,
) -> Clip:
    return Clip(cid, video, day, session, t, status, diver, reviewed, {}, skipped)


def generate_session(
    seed: int,
    *,
    n_divers: int = 6,
    n_laps: int = 16,
    jitter: tuple[float, float] = (13.0, 27.0),
    swap_p: float = 0.30,
    skip_p: float = 0.08,
    reject_rate: float = 0.0,
    depart_lap: int | None = None,
    arrive_lap: int | None = None,
    session: str = "s1",
    id_offset: int = 1,
) -> list[Clip]:
    rng = random.Random(seed)
    divers = list(range(1, n_divers + 1))
    arrived = n_divers + 1
    clips: list[Clip] = []
    t = 1000.0
    cid = id_offset
    for lap in range(n_laps):
        if depart_lap is not None and lap == depart_lap and n_divers in divers:
            divers.remove(n_divers)
        if arrive_lap is not None and lap == arrive_lap:
            divers.append(arrived)
        if rng.random() < swap_p and len(divers) >= 2:
            i = rng.randrange(len(divers) - 1)
            divers[i : i + 2] = reversed(divers[i : i + 2])
        for d in divers:
            if rng.random() < skip_p:
                continue
            t += rng.uniform(*jitter)
            clips.append(make_clip(cid, t, d, status="kept", session=session))
            cid += 1
            if rng.random() < reject_rate:
                dt_rej = rng.uniform(1.5, 4.5) if rng.random() < 0.5 else rng.uniform(6.0, 12.0)
                clips.append(make_clip(cid, t + dt_rej, None, status="rejected", session=session))
                cid += 1
    clips.sort(key=lambda c: (c.time, c.id))
    return clips


def assert_valid_distributions(pred: dict[int, dict[int, float]], expected_divers: set[int]) -> None:
    assert pred
    for dist in pred.values():
        assert set(dist) == expected_divers
        for prob in dist.values():
            assert isinstance(prob, float)
            assert math.isfinite(prob) and 0.0 <= prob <= 1.0
        assert math.isclose(sum(dist.values()), 1.0, rel_tol=1e-9, abs_tol=1e-12)


def test_api_validation_empty_and_single_diver():
    c1 = make_clip(1, 100.0, 7)
    c2 = make_clip(2, 120.0, 7)
    q1 = make_clip(3, 140.0, None, status="pending")
    q2 = make_clip(4, 160.0, None, status="rejected")

    assert scores([], [q1]) == {}
    assert scores([c1, c2], []) == {}
    assert scores([c1, c2], [q1, q2]) == {3: {7: 1.0}, 4: {7: 1.0}}

    with pytest.raises(ValueError, match="Overlapping"):
        scores([c1], [c1])
    with pytest.raises(ValueError, match="Duplicate"):
        scores([c1], [q1, q1])


def test_ignores_query_labels_unconfirmed_refs_and_other_sessions():
    s1 = generate_session(11, n_divers=4, n_laps=10, swap_p=0.0, skip_p=0.0, session="s1")
    s2 = generate_session(
        22, n_divers=4, n_laps=10, swap_p=0.0, skip_p=0.0, session="s2", id_offset=500
    )
    refs_s1 = s1[:16]
    queries_s1 = s1[16:]

    # Mix unconfirmed refs (rejected/pending/diver=None) and another session's refs.
    polluted_refs = list(refs_s1) + [
        make_clip(901, 1015.0, 99, status="rejected", session="s1"),
        make_clip(902, 1035.0, 98, status="pending", session="s1"),
        make_clip(903, 1055.0, None, status="kept", session="s1"),
    ] + s2
    other_session_query = make_clip(999, 1500.0, None, status="pending", session="s3")

    clean_hidden = [replace(q, status="pending", diver=None, reviewed="", skipped=False) for q in queries_s1]
    adversarial = [
        replace(q, status="rejected", diver=999, reviewed="2099-01-01", skipped=True)
        for q in queries_s1
    ]

    pred_clean = scores(refs_s1, clean_hidden)
    pred_polluted = scores(polluted_refs, adversarial + [other_session_query])

    assert 999 not in pred_polluted
    assert pred_polluted == pred_clean
    assert_valid_distributions(pred_clean, {1, 2, 3, 4})

    # Invariant to arbitrary input ordering of refs and queries.
    rng = random.Random(7)
    shuf_refs = list(refs_s1)
    shuf_queries = list(clean_hidden)
    rng.shuffle(shuf_refs)
    rng.shuffle(shuf_queries)
    assert scores(shuf_refs, shuf_queries) == pred_clean


def test_bidirectional_extrapolation_and_time_reversal_symmetry():
    clips = generate_session(100, n_divers=6, n_laps=16, jitter=(18.0, 22.0), swap_p=0.0, skip_p=0.0)
    n_ref = 30
    fwd_refs, fwd_queries = clips[:n_ref], clips[n_ref:]
    bwd_refs, bwd_queries = clips[-n_ref:], clips[:-n_ref]

    fwd_pred = scores(fwd_refs, [replace(q, status="pending", diver=None) for q in fwd_queries])
    bwd_pred = scores(bwd_refs, [replace(q, status="pending", diver=None) for q in bwd_queries])

    fwd_acc = sum(max(fwd_pred[q.id], key=fwd_pred[q.id].get) == q.diver for q in fwd_queries) / len(fwd_queries)
    bwd_acc = sum(max(bwd_pred[q.id], key=bwd_pred[q.id].get) == q.diver for q in bwd_queries) / len(bwd_queries)
    assert fwd_acc >= 0.90
    assert bwd_acc >= 0.90

    # Exact mirror test: reversing timestamps must yield matching probabilities.
    t_max = clips[-1].time
    mirrored = sorted(
        (replace(c, time=t_max - c.time + 1000.0) for c in clips),
        key=lambda c: (c.time, c.id),
    )
    mirror_pred = scores(
        mirrored[-n_ref:],
        [replace(q, status="pending", diver=None) for q in mirrored[:-n_ref]],
    )
    for q in fwd_queries:
        assert mirror_pred[q.id] == pytest.approx(fwd_pred[q.id], abs=5e-3)


def test_irregular_rotation_outperforms_nearest_neighbor_and_tolerates_rejects():
    top1 = nn_top1 = total = 0
    for seed in range(200, 208):
        clips = generate_session(
            seed,
            n_divers=6,
            n_laps=16,
            jitter=(12.0, 28.0),
            swap_p=0.35,
            skip_p=0.09,
            reject_rate=0.25,
        )
        rng = random.Random(seed + 500)
        kept_idx = [i for i, c in enumerate(clips) if c.status == "kept"]
        chosen = set(rng.sample(kept_idx, int(len(kept_idx) * 0.40)))
        refs = [c for i, c in enumerate(clips) if i in chosen]
        queries = [c for i, c in enumerate(clips) if i not in chosen]
        hidden = [replace(q, status="pending", diver=None) for q in queries]

        pred = scores(refs, hidden)
        ref_divers = {r.diver for r in refs if r.diver is not None}
        assert_valid_distributions(pred, ref_divers)

        ref_pool = [{"key": r.session, "id": r.id, "t": r.time, "diver": r.diver} for r in refs]
        for q in queries:
            if q.status != "kept" or q.diver not in ref_divers:
                continue
            ranked = sorted(pred[q.id], key=pred[q.id].get, reverse=True)
            nn = rank_temporal(ref_pool, {"key": q.session, "t": q.time})
            total += 1
            top1 += int(ranked[0] == q.diver)
            nn_top1 += int(bool(nn) and nn[0] == q.diver)

    acc = top1 / total
    nn_acc = nn_top1 / total
    assert acc >= 0.45
    assert acc > nn_acc + 0.15


def test_handles_departures_arrivals_and_mid_session_order_change():
    # Departure: diver 6 leaves at lap 6; late queries should give diver 6 low probability.
    dep_clips = generate_session(301, n_divers=6, n_laps=18, swap_p=0.1, skip_p=0.0, depart_lap=6)
    dep_refs = [c for i, c in enumerate(dep_clips) if i % 7 in (0, 2, 5)]
    dep_queries = [c for i, c in enumerate(dep_clips) if i % 7 not in (0, 2, 5)]
    assert sum(r.diver == 6 for r in dep_refs) >= 2
    dep_pred = scores(dep_refs, [replace(q, status="pending", diver=None) for q in dep_queries])
    late_queries = [q for q in dep_queries if q.time > dep_clips[int(len(dep_clips) * 0.7)].time]
    mean_departed_prob = sum(dep_pred[q.id][6] for q in late_queries) / len(late_queries)
    assert mean_departed_prob < 0.08

    # Arrival: diver 6 joins at lap 10; early queries should give diver 6 low probability.
    arr_clips = generate_session(302, n_divers=5, n_laps=18, swap_p=0.1, skip_p=0.0, arrive_lap=10)
    arr_refs = [c for i, c in enumerate(arr_clips) if i % 7 in (0, 2, 5)]
    arr_queries = [c for i, c in enumerate(arr_clips) if i % 7 not in (0, 2, 5)]
    assert sum(r.diver == 6 for r in arr_refs) >= 2
    arr_pred = scores(arr_refs, [replace(q, status="pending", diver=None) for q in arr_queries])
    early_queries = [q for q in arr_queries if q.time < arr_clips[int(len(arr_clips) * 0.3)].time]
    mean_arrived_prob = sum(arr_pred[q.id][6] for q in early_queries) / len(early_queries)
    assert mean_arrived_prob < 0.08

    # Permanent mid-session order change: 1-2-3-4-5 switches to 1-4-3-2-5 halfway through.
    order_clips: list[Clip] = []
    t = 1000.0
    cid = 1
    for lap in range(20):
        order = [1, 2, 3, 4, 5] if lap < 10 else [1, 4, 3, 2, 5]
        for d in order:
            t += 20.0
            order_clips.append(make_clip(cid, t, d))
            cid += 1
    # Label every other lap (keep odd laps) and query even laps in both halves.
    o_refs = [c for idx, c in enumerate(order_clips) if (idx // 5) % 2 == 0]
    o_queries = [c for idx, c in enumerate(order_clips) if (idx // 5) % 2 == 1]
    o_pred = scores(o_refs, [replace(q, status="pending", diver=None) for q in o_queries])
    # Check accuracy well inside both halves (away from exact switch boundary).
    check = [q for q in o_queries if q.id <= 45 or q.id >= 61]
    acc = sum(max(o_pred[q.id], key=o_pred[q.id].get) == q.diver for q in check) / len(check)
    assert acc >= 0.85


def test_sparse_one_ref_per_diver_and_edge_cases():
    # Only 1 ref per diver at the start: must still infer next round cleanly.
    clips = generate_session(401, n_divers=5, n_laps=6, jitter=(19.0, 21.0), swap_p=0.0, skip_p=0.0)
    refs, queries = clips[:5], clips[5:]
    pred = scores(refs, [replace(q, status="pending", diver=None) for q in queries])
    first_round_acc = sum(max(pred[q.id], key=pred[q.id].get) == q.diver for q in queries[:10]) / 10
    assert first_round_acc >= 0.80

    # Cross-camera simultaneous ref should neither leak nor falsely repel the true diver.
    cam1 = [make_clip(i + 1, 1000.0 + i * 20.0, (i % 4) + 1, video=1) for i in range(16)]
    # Query is camera 2's view of clip 9 (t=1160.0, diver 1), 0.4s offset.
    cam2_q = make_clip(100, 1160.4, None, status="pending", video=2)
    cam_pred = scores(cam1, [cam2_q])
    assert_valid_distributions(cam_pred, {1, 2, 3, 4})
    assert max(cam_pred[100], key=cam_pred[100].get) == 1

    # Degenerate identical timestamps must return finite normalized probabilities.
    same_t_refs = [make_clip(1, 500.0, 1), make_clip(2, 500.0, 2), make_clip(3, 500.0, 1)]
    same_t_q = [make_clip(4, 500.0, None, status="pending")]
    same_t_pred = scores(same_t_refs, same_t_q)
    assert_valid_distributions(same_t_pred, {1, 2})


def test_efficiency_for_200_clips():
    clips = generate_session(
        501, n_divers=12, n_laps=18, jitter=(12.0, 26.0), swap_p=0.25, skip_p=0.08, reject_rate=0.20
    )[:200]
    rng = random.Random(501)
    kept_idx = [i for i, c in enumerate(clips) if c.status == "kept"]
    chosen = set(rng.sample(kept_idx, int(len(kept_idx) * 0.35)))
    refs = [c for i, c in enumerate(clips) if i in chosen]
    queries = [replace(c, status="pending", diver=None) for i, c in enumerate(clips) if i not in chosen]

    start = time.perf_counter()
    pred = scores(refs, queries)
    elapsed = time.perf_counter() - start

    assert elapsed < 1.0
    assert len(pred) == len(queries)
    assert_valid_distributions(pred, {r.diver for r in refs if r.diver is not None})


def test_unknown_diagnostic_preserves_known_distribution_and_masks_labels():
    clips = generate_session(301)
    refs, targets = clips[::2], clips[1::2]
    masked = [replace(c, status='pending', diver=None) for c in targets]
    unknown = {-1: 1.0}
    expected = scores(refs, masked)
    assert scores(refs, targets, unknown=unknown) == expected
    assert set(unknown) == {q.id for q in targets}
    assert all(0 <= p <= 1 for p in unknown.values())
    blind = {}
    scores(refs, masked, unknown=blind)
    assert unknown == blind
    scores(refs[:1], masked, unknown=blind)
    assert not blind
