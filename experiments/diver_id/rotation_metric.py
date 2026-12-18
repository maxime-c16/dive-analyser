"""Session rotation and timing metric for open-set DiverID."""
from __future__ import annotations

from collections import defaultdict
import math
from typing import Iterable

import numpy as np

from automatic_review import Clip

_RENEWAL_FLOOR = 0.06
UNSEEN_TRANSITION = 0.02
_BASE_SKIP_PROB = 0.02
_MAX_SKIP_PROB = 0.68
_SIMULTANEOUS_CAP_S = 2.0
_EM_ITERS = 3


def scores(refs: Iterable[Clip], queries: Iterable[Clip], *, unknown: dict[int, float] | None = None) -> dict[int, dict[int, float]]:
    """Estimate diver probability distributions for unlabeled queries from session timing.

    Uses only same-session confirmed kept references and unlabeled query timestamps,
    reasoning bidirectionally over irregular turn cycles, swaps, skips, departures,
    and injected reject clips. Never inspects query labels or status.
    """
    # Optional diagnostic, conditional on a real turn. No estimate for an
    # empty or singleton roster, or a degenerate clock.
    if unknown is not None:
        unknown.clear()
    ref_list = list(refs)
    query_list = list(queries)
    if not query_list:
        return {}

    query_ids = {q.id for q in query_list}
    if len(query_ids) != len(query_list):
        raise ValueError("Duplicate query IDs")
    if {r.id for r in ref_list} & query_ids:
        raise ValueError("Overlapping queries and references")

    refs_by_session: dict[str, list[Clip]] = defaultdict(list)
    for r in ref_list:
        if r.status == "kept" and r.diver is not None and math.isfinite(r.time):
            refs_by_session[r.session].append(r)

    queries_by_session: dict[str, list[Clip]] = defaultdict(list)
    for q in query_list:
        if math.isfinite(q.time):
            queries_by_session[q.session].append(q)

    result: dict[int, dict[int, float]] = {}
    for session, session_queries in queries_by_session.items():
        session_refs = refs_by_session.get(session)
        if not session_refs:
            continue
        divers = sorted({int(r.diver) for r in session_refs if r.diver is not None})
        if len(divers) == 1:
            only = divers[0]
            for q in session_queries:
                result[q.id] = {only: 1.0}
            continue
        result.update(_score_session(session_refs, session_queries, divers, unknown))
    return result


def _merge_simultaneous_refs(
    session_refs: list[Clip], diver_to_idx: dict[int, int]
) -> list[tuple[float, int, set[int], int]]:
    """Collapse cross-camera simultaneous refs of the same diver into one physical turn."""
    ordered = sorted(session_refs, key=lambda c: (c.time, c.id))
    merged: list[tuple[float, int, set[int], int]] = []
    last_by_diver: dict[int, int] = {}
    for clip in ordered:
        d_idx = diver_to_idx[int(clip.diver)]  # type: ignore[arg-type]
        prev_pos = last_by_diver.get(d_idx)
        if prev_pos is not None:
            prev_t, prev_d, prev_videos, prev_id = merged[prev_pos]
            if (
                clip.video not in prev_videos
                and abs(clip.time - prev_t) <= _SIMULTANEOUS_CAP_S
            ):
                count = len(prev_videos)
                new_t = (prev_t * count + clip.time) / (count + 1)
                prev_videos.add(clip.video)
                merged[prev_pos] = (new_t, prev_d, prev_videos, min(prev_id, clip.id))
                continue
        last_by_diver[d_idx] = len(merged)
        merged.append((float(clip.time), d_idx, {clip.video}, clip.id))
    merged.sort(key=lambda item: (item[0], item[3]))
    return merged


def _estimate_cadence(times: np.ndarray) -> float:
    """Estimate typical inter-dive cadence robustly against bursts/rejects and breaks."""
    diffs = np.diff(times)
    pos = diffs[diffs > 0.0]
    if pos.size == 0:
        return 0.0
    if pos.size < 3:
        return float(np.median(pos))
    q75 = float(np.percentile(pos, 75))
    core = pos[(pos >= 0.2 * q75) & (pos <= 4.0 * q75)]
    if core.size == 0:
        core = pos
    cadence = float(np.median(core))
    refined = pos[(pos >= 0.25 * cadence) & (pos <= 3.5 * cadence)]
    if refined.size >= 3:
        cadence = float(np.median(refined))
    return cadence


def _estimate_period(
    anchor_times: np.ndarray,
    anchor_divers: np.ndarray,
    cadence: float,
    num_divers: int,
    t_prior: float | None = None,
) -> tuple[float, float, float, float]:
    """Estimate fundamental cycle period, irregularity (CV), confidence, and period SE.

    Uses contrastive wrapped-renewal coherence between same-diver and different-diver
    anchor pairs so sparse labels (multi-round gaps) and sub-harmonics are disambiguated.
    """
    prior = t_prior if t_prior is not None else max(2.0 * cadence, num_divers * cadence)
    n = anchor_times.size
    if n < 2 or cadence <= 0.0:
        return prior, 0.20, 0.0, 0.12

    # Gather consecutive clean same-diver gaps to anchor candidate bounds.
    consec_gaps: list[float] = []
    for d in np.unique(anchor_divers):
        dt = np.diff(anchor_times[anchor_divers == d])
        consec_gaps.extend(float(g) for g in dt if g > 1.2 * cadence)

    if not consec_gaps:
        return prior, 0.20, 0.0, 0.12

    consec_arr = np.array(consec_gaps, dtype=float)
    span = float(anchor_times[-1] - anchor_times[0])
    t_lo = max(1.5 * cadence, 0.45 * min(prior, float(consec_arr.min())))
    t_hi = min(max(span, 2.0 * prior), max(2.2 * prior, 1.35 * float(np.median(consec_arr))))
    if t_hi <= t_lo * 1.05:
        t_hi = t_lo * 2.5

    # Build candidate period grid: log-spaced plus observed gaps and low integer divisors.
    grid = list(np.geomspace(t_lo, t_hi, 72))
    grid.append(prior)
    for g in consec_arr:
        for div in (1.0, 2.0, 3.0):
            cand = g / div
            if t_lo <= cand <= t_hi:
                grid.append(cand)
    candidates = np.unique(np.array(grid, dtype=float))

    # Pairwise lags within coherence horizon.
    max_lag = 4.5 * t_hi
    pair_dt_list: list[np.ndarray] = []
    pair_same_list: list[np.ndarray] = []
    for i in range(n - 1):
        right = int(np.searchsorted(anchor_times, anchor_times[i] + max_lag, side="right"))
        if right <= i + 1:
            continue
        dts = anchor_times[i + 1 : right] - anchor_times[i]
        mask = dts > 0.25 * cadence
        if not np.any(mask):
            continue
        pair_dt_list.append(dts[mask])
        pair_same_list.append(anchor_divers[i + 1 : right][mask] == anchor_divers[i])

    if not pair_dt_list:
        return prior, 0.20, 0.0, 0.12

    pair_dt = np.concatenate(pair_dt_list)
    pair_same = np.concatenate(pair_same_list)
    same_dt = pair_dt[pair_same]
    diff_dt = pair_dt[~pair_same]
    if same_dt.size == 0:
        return prior, 0.20, 0.0, 0.12

    def _coherence(dts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if dts.size == 0:
            zeros = np.zeros(candidates.size, dtype=float)
            return zeros, zeros
        u = dts[:, None] / candidates[None, :]
        in_range = u <= 4.5
        m = np.maximum(1.0, np.round(u))
        err = np.abs(u - m)
        sigma = 0.14 * np.sqrt(m)
        k_val = np.exp(-0.5 * (err / sigma) ** 2) * in_range
        w = np.exp(-0.45 * u) * in_range
        num = (w * k_val).sum(axis=0)
        den = w.sum(axis=0)
        lag1 = (k_val * (u < 1.45)).sum(axis=0)
        return num / (den + 0.75), lag1

    same_coh, same_lag1 = _coherence(same_dt)
    diff_coh, diff_lag1 = _coherence(diff_dt)

    lag1_bonus = 0.12 * (same_lag1 - 0.5 * diff_lag1) / (same_lag1 + diff_lag1 + 2.0)
    prior_reg = -0.03 * np.log(candidates / prior) ** 2
    objective = same_coh - 1.15 * diff_coh + lag1_bonus + prior_reg
    best_idx = int(np.argmax(objective))
    t_grid = float(candidates[best_idx])
    contrast = float(same_coh[best_idx] - diff_coh[best_idx])
    confidence = float(np.clip(contrast * 2.2, 0.0, 1.0))

    # Continuous refinement of period within the winning basin using nearby same-diver lags.
    u_ref = same_dt / t_grid
    m_ref = np.maximum(1.0, np.round(u_ref))
    err_ref = np.abs(u_ref - m_ref)
    in_basin = (u_ref <= 3.5) & (err_ref <= 0.35 * np.sqrt(m_ref))
    if int(in_basin.sum()) >= 2:
        w_ref = np.exp(-0.5 * (err_ref[in_basin] / (0.18 * np.sqrt(m_ref[in_basin]))) ** 2)
        w_ref *= np.exp(-0.35 * u_ref[in_basin])
        t_best = float(np.sum(w_ref * (same_dt[in_basin] / m_ref[in_basin])) / np.sum(w_ref))
    else:
        t_best = t_grid

    # Estimate cycle CV and relative period estimation SE (accounts for finite-sample drift).
    near_same = same_dt[same_dt <= 2.5 * t_best]
    if near_same.size >= 3:
        u = near_same / t_best
        m = np.maximum(1.0, np.round(u))
        norm_err = np.abs(u - m) / np.sqrt(m)
        mad_cv = 1.4826 * float(np.median(norm_err))
        cv = (near_same.size * mad_cv + 4.0 * 0.18) / (near_same.size + 4.0)
        cv = float(np.clip(cv, 0.10, 0.34))
    else:
        cv = 0.20

    # Independent degrees of freedom roughly bounded by number of consecutive same-diver gaps.
    n_indep = max(1.0, float(consec_arr.size))
    period_se = float(np.clip(cv / math.sqrt(n_indep) + 0.015, 0.025, 0.14))
    return t_best, cv, confidence, period_se


def _renewal_density(delta: float, period: float, cv: float, period_se: float) -> float:
    """Dimensionless renewal likelihood with both random-walk and period-SE drift."""
    if period <= 0.0 or delta <= 0.0:
        return _RENEWAL_FLOOR
    u = delta / period
    if u > 12.0:
        return 1.0
    m_max = max(8, int(math.ceil(u)) + 4)
    ms = np.arange(1, m_max + 1, dtype=float)
    # Variance grows as m * cv^2 (cycle jitter) + m^2 * period_se^2 (period uncertainty).
    stds = np.sqrt(ms * (cv * cv) + (ms * ms) * (period_se * period_se))
    z = (u - ms) / stds
    density = float(np.sum(np.exp(-0.5 * z * z) / (math.sqrt(2.0 * math.pi) * stds)))
    return _RENEWAL_FLOOR + (1.0 - _RENEWAL_FLOOR) * density


def _build_local_periods(
    anchor_times: np.ndarray,
    anchor_divers: np.ndarray,
    query_times: np.ndarray,
    cadence: float,
    num_divers: int,
    t_global: float,
) -> np.ndarray:
    """Estimate smooth local cycle period at each query time to handle roster size drift."""
    if query_times.size == 0:
        return np.empty(0, dtype=float)
    span = float(anchor_times[-1] - anchor_times[0]) if anchor_times.size >= 2 else 0.0
    if anchor_times.size < 18 or span < 7.0 * t_global or t_global <= 0.0:
        return np.full(query_times.size, t_global, dtype=float)

    n_knots = int(np.clip(round(span / (3.5 * t_global)) + 1, 3, 10))
    knots = np.linspace(float(anchor_times[0]), float(anchor_times[-1]), n_knots)
    radius = 4.0 * t_global
    knot_periods = np.full(n_knots, t_global, dtype=float)
    for idx, center in enumerate(knots):
        mask = np.abs(anchor_times - center) <= radius
        if int(mask.sum()) < 12:
            continue
        sub_t = anchor_times[mask]
        sub_d = anchor_divers[mask]
        n_sub_divers = int(np.unique(sub_d).size)
        if n_sub_divers < 2:
            continue
        t_loc, _, conf, _ = _estimate_period(
            sub_t, sub_d, cadence, n_sub_divers, t_prior=t_global
        )
        blend = 0.65 * conf * min(1.0, sub_t.size / 20.0)
        knot_periods[idx] = blend * t_loc + (1.0 - blend) * t_global

    interp = np.interp(query_times, knots, knot_periods)
    # Fade smoothly back toward t_global when extrapolating outside the anchor time range.
    outside = np.maximum(
        0.0,
        np.maximum(float(anchor_times[0]) - query_times, query_times - float(anchor_times[-1])),
    )
    fade = np.exp(-outside / (2.5 * t_global))
    return fade * interp + (1.0 - fade) * t_global


def _diver_period_ratios(
    anchor_times: np.ndarray,
    anchor_divers: np.ndarray,
    num_divers: int,
    t_global: float,
) -> np.ndarray:
    """Empirical-Bayes per-diver period multiplier relative to session period."""
    ratios = np.ones(num_divers, dtype=float)
    if t_global <= 0.0:
        return ratios
    for d in range(num_divers):
        dt = np.diff(anchor_times[anchor_divers == d])
        single = dt[(dt >= 0.55 * t_global) & (dt <= 1.55 * t_global)]
        if single.size >= 2:
            med_ratio = float(np.median(single)) / t_global
            ratios[d] = (single.size * med_ratio + 4.0) / (single.size + 4.0)
    return ratios


def _build_transition_matrices(
    node_times: np.ndarray,
    edges: list[tuple[float, int, int, float]],
    soft_counts: np.ndarray,
    num_divers: int,
    cadence: float,
    t_global: float,
) -> np.ndarray:
    """Construct locally-adaptive (M, K+1, K+1) Markov transition matrices."""
    m_len = node_times.size
    n_states = num_divers + 1
    unseen = num_divers

    # Prior counts: discourage immediate self-repeat unless actually observed.
    prior_counts = np.full((num_divers, num_divers), 0.45 / max(1, num_divers - 1), dtype=float)
    np.fill_diagonal(prior_counts, 0.03)

    global_counts = np.zeros((num_divers, num_divers), dtype=float)
    for _, src, dst, weight in edges:
        global_counts[src, dst] += weight

    tau_order = max(6.0 * t_global, 12.0 * cadence, 1.0)
    if edges:
        edge_times = np.array([e[0] for e in edges], dtype=float)
        edge_src = np.array([e[1] for e in edges], dtype=int)
        edge_dst = np.array([e[2] for e in edges], dtype=int)
        edge_w = np.array([e[3] for e in edges], dtype=float)
    else:
        edge_times = np.empty(0, dtype=float)
        edge_src = np.empty(0, dtype=int)
        edge_dst = np.empty(0, dtype=int)
        edge_w = np.empty(0, dtype=float)

    uniform_row = np.full(n_states, (1.0 - UNSEEN_TRANSITION) / num_divers, dtype=float)
    uniform_row[unseen] = UNSEEN_TRANSITION

    trans = np.empty((m_len, n_states, n_states), dtype=float)
    trans[0] = uniform_row[None, :]

    for m in range(1, m_len):
        mid_t = 0.5 * (node_times[m - 1] + node_times[m])
        if edge_times.size > 0:
            kern = edge_w * np.exp(-np.abs(mid_t - edge_times) / tau_order)
            local_counts = np.zeros((num_divers, num_divers), dtype=float)
            np.add.at(local_counts, (edge_src, edge_dst), kern)
            # Blend local counts with global counts so prefix/suffix splits keep order.
            local_mass = float(local_counts.sum())
            loc_share = 0.55 * (local_mass / (local_mass + 4.0))
            counts = (
                prior_counts
                + (1.0 - loc_share) * global_counts
                + loc_share * local_counts * (global_counts.sum() / max(local_mass, 1e-9))
                + soft_counts
            )
        else:
            counts = prior_counts + soft_counts

        row_sums = counts.sum(axis=1, keepdims=True)
        known_mat = counts / np.maximum(row_sums, 1e-12)

        mat = np.zeros((n_states, n_states), dtype=float)
        mat[:num_divers, :num_divers] = (1.0 - UNSEEN_TRANSITION) * known_mat
        mat[:num_divers, unseen] = UNSEEN_TRANSITION
        mat[unseen, :num_divers] = (1.0 - UNSEEN_TRANSITION) / num_divers
        mat[unseen, unseen] = UNSEEN_TRANSITION

        # Smoothly decay transition certainty across long session breaks.
        gap = float(node_times[m] - node_times[m - 1])
        if cadence > 0.0 and gap > 3.5 * cadence:
            decay = math.exp(-(gap / cadence - 3.5) / 5.0)
            mat = decay * mat + (1.0 - decay) * uniform_row[None, :]
        trans[m] = mat

    return trans


def _forward_backward(
    trans: np.ndarray,
    phi: np.ndarray,
    ref_divers: np.ndarray,
    skip_probs: np.ndarray,
    lambda_skip: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Exact scaled forward-backward in the skip-capable turn-order HMM."""
    m_len, n_states = phi.shape
    eye = np.eye(n_states, dtype=float)
    step_mats = np.empty((m_len, n_states, n_states), dtype=float)

    for m in range(m_len):
        d = int(ref_divers[m])
        if d >= 0:
            mat = np.zeros((n_states, n_states), dtype=float)
            mat[:, d] = trans[m, :, d]
            step_mats[m] = mat
        else:
            p_skip = float(skip_probs[m])
            step_mats[m] = (
                (1.0 - p_skip) * (trans[m] * phi[m][None, :])
                + p_skip * float(lambda_skip[m]) * eye
            )

    init = np.full(n_states, 1.0 / n_states, dtype=float)
    alpha = np.empty((m_len, n_states), dtype=float)
    prev = init
    for m in range(m_len):
        vec = prev @ step_mats[m]
        total = float(vec.sum())
        if total <= 0.0 or not math.isfinite(total):
            vec = init.copy()
        else:
            vec /= total
        alpha[m] = vec
        prev = vec

    beta = np.empty((m_len, n_states), dtype=float)
    nxt = np.ones(n_states, dtype=float)
    beta[m_len - 1] = nxt
    for m in range(m_len - 2, -1, -1):
        vec = step_mats[m + 1] @ nxt
        total = float(vec.sum())
        if total <= 0.0 or not math.isfinite(total):
            vec = np.ones(n_states, dtype=float)
        else:
            vec /= total
        beta[m] = vec
        nxt = vec

    return alpha, beta, step_mats


def _score_session(
    session_refs: list[Clip],
    session_queries: list[Clip],
    divers: list[int],
    unknown: dict[int, float] | None = None,
) -> dict[int, dict[int, float]]:
    """Run full bidirectional timing + skip-HMM inference for a single session."""
    num_divers = len(divers)
    diver_to_idx = {d: idx for idx, d in enumerate(divers)}
    anchors = _merge_simultaneous_refs(session_refs, diver_to_idx)

    # Check if any query has a simultaneous cross-camera ref (different video within 2s).
    # Handle any such query separately with that simultaneous ref masked to avoid leakage
    # or false immediate-repeat repulsion.
    if anchors:
        all_times_raw = np.sort(
            np.array(
                [a[0] for a in anchors] + [float(q.time) for q in session_queries],
                dtype=float,
            )
        )
        raw_cadence = _estimate_cadence(all_times_raw)
        dup_tol = min(_SIMULTANEOUS_CAP_S, 0.25 * raw_cadence) if raw_cadence > 0.0 else 0.0
    else:
        dup_tol = 0.0

    masked_queries: list[Clip] = []
    regular_queries: list[Clip] = []
    if dup_tol > 0.0:
        for q in session_queries:
            has_cross_cam = any(
                abs(a[0] - q.time) <= dup_tol and q.video not in a[2]
                for a in anchors
            )
            if has_cross_cam:
                masked_queries.append(q)
            else:
                regular_queries.append(q)
    else:
        regular_queries = list(session_queries)

    out: dict[int, dict[int, float]] = {}
    if regular_queries:
        out.update(_infer_batch(anchors, regular_queries, divers, unknown))

    for q in masked_queries:
        kept_anchors = [
            a for a in anchors if not (abs(a[0] - q.time) <= dup_tol and q.video not in a[2])
        ]
        if not kept_anchors:
            uniform = 1.0 / num_divers
            out[q.id] = {d: uniform for d in divers}
        else:
            # Preserve all session query timestamps while masking only the simultaneous ref.
            sub_unknown: dict[int, float] = {}
            sub_out = _infer_batch(kept_anchors, session_queries, divers, sub_unknown)
            if unknown is not None and q.id in sub_unknown:
                unknown[q.id] = sub_unknown[q.id]
            out[q.id] = sub_out[q.id]
    return out


def _infer_batch(
    anchors: list[tuple[float, int, set[int], int]],
    queries: list[Clip],
    divers: list[int],
    unknown: dict[int, float] | None = None,
) -> dict[int, dict[int, float]]:
    """Core inference on a clean set of anchors and unlabeled queries."""
    num_divers = len(divers)
    n_states = num_divers + 1

    # Unified sorted timeline: (time, is_query, id, diver_idx)
    nodes: list[tuple[float, int, int, int]] = []
    for t, d_idx, _, ref_id in anchors:
        nodes.append((t, 0, ref_id, d_idx))
    for q in queries:
        nodes.append((float(q.time), 1, q.id, -1))
    nodes.sort(key=lambda x: (x[0], x[1], x[2]))

    m_len = len(nodes)
    node_times = np.array([n[0] for n in nodes], dtype=float)
    ref_divers = np.array([n[3] for n in nodes], dtype=int)
    node_ids = [n[2] for n in nodes]

    cadence = _estimate_cadence(node_times)
    anchor_times = np.array([a[0] for a in anchors], dtype=float)
    anchor_divers = np.array([a[1] for a in anchors], dtype=int)

    # Degenerate zero-cadence fallback (all clips at exact same timestamp).
    if cadence <= 0.0:
        counts = np.bincount(anchor_divers, minlength=num_divers).astype(float) + 1.0
        probs = counts / counts.sum()
        dist = {divers[k]: float(probs[k]) for k in range(num_divers)}
        return {q.id: dict(dist) for q in queries}

    t_global, cv_global, conf_global, period_se = _estimate_period(
        anchor_times, anchor_divers, cadence, num_divers
    )
    diver_ratios = _diver_period_ratios(anchor_times, anchor_divers, num_divers, t_global)
    diver_times = [anchor_times[anchor_divers == d] for d in range(num_divers)]

    query_indices = np.where(ref_divers < 0)[0]
    query_times = node_times[query_indices]
    local_periods = _build_local_periods(
        anchor_times, anchor_divers, query_times, cadence, num_divers, t_global
    )

    # Local activity prior: uniform baseline avoids amplifying prefix/suffix cutoff counts,
    # while strongly suppressing divers absent during active anchor intervals (departures/arrivals).
    unif_share = 1.0 / num_divers
    tau_act = max(4.0 * t_global, 8.0 * cadence)

    # Local emission potentials phi[m, k] and skip parameters.
    phi = np.ones((m_len, n_states), dtype=float)
    skip_probs = np.zeros(m_len, dtype=float)
    lambda_skip = np.ones(m_len, dtype=float)

    for q_pos, m in enumerate(query_indices):
        t = float(node_times[m])
        t_loc = float(local_periods[q_pos])

        # Local activity kernel across all anchors (handles arrivals & departures).
        act_weights = np.exp(-np.abs(t - anchor_times) / tau_act)
        act_total = float(act_weights.sum())
        act_by_diver = np.zeros(num_divers, dtype=float)
        np.add.at(act_by_diver, anchor_divers, act_weights)
        activity = (act_by_diver + 2.5 * unif_share) / (act_total + 2.5)
        act_factor = np.power(np.maximum(activity, 1e-6), 0.65)

        ren_vec = np.ones(num_divers, dtype=float)
        for d in range(num_divers):
            d_t = diver_times[d]
            if d_t.size == 0:
                ren_vec[d] = 1.0
                continue
            period_d = t_loc * float(diver_ratios[d])
            ins = int(np.searchsorted(d_t, t))
            has_prev = ins > 0
            has_next = ins < d_t.size
            if has_prev and has_next:
                gap_l = t - float(d_t[ins - 1])
                gap_r = float(d_t[ins]) - t
                gap_tot = float(d_t[ins] - d_t[ins - 1])
                l_l = _renewal_density(gap_l, period_d, cv_global, period_se)
                l_r = _renewal_density(gap_r, period_d, cv_global, period_se)
                l_tot = _renewal_density(gap_tot, period_d, cv_global, period_se)
                ren_vec[d] = (l_l * l_r) / max(l_tot, 0.55)
            elif has_prev:
                ren_vec[d] = _renewal_density(
                    t - float(d_t[ins - 1]), period_d, cv_global, period_se
                )
            elif has_next:
                ren_vec[d] = _renewal_density(
                    float(d_t[ins]) - t, period_d, cv_global, period_se
                )

        # Temper renewal exponent by distance to nearest anchor so long unlabeled runs
        # do not repeatedly multiply correlated stale clock-drift bias into the HMM.
        a_ins = int(np.searchsorted(anchor_times, t))
        d_near_anchor = math.inf
        if a_ins > 0:
            d_near_anchor = min(d_near_anchor, t - float(anchor_times[a_ins - 1]))
        if a_ins < anchor_times.size:
            d_near_anchor = min(d_near_anchor, float(anchor_times[a_ins]) - t)
        u_anchor = d_near_anchor / max(t_loc, 1e-6)
        ren_exp = 0.85 / (1.0 + (u_anchor / 1.35) ** 2)
        phi_known = np.power(np.maximum(ren_vec, 1e-6), ren_exp) * act_factor
        phi[m, :num_divers] = phi_known
        baseline = float(np.median(act_factor))
        phi[m, num_divers] = 0.65 * baseline
        lambda_skip[m] = 0.75 * baseline

        # Symmetric nearest-neighbor gap AND 2-step span catch both burst and mid-gap rejects.
        gap_left = t - float(node_times[m - 1]) if m > 0 else math.inf
        gap_right = float(node_times[m + 1]) - t if m + 1 < m_len else math.inf
        dt_near = min(gap_left, gap_right)
        span2 = gap_left + gap_right
        burst = 0.0
        if math.isfinite(dt_near) and dt_near < 0.65 * cadence:
            burst = max(burst, math.exp(-((dt_near / (0.32 * cadence)) ** 2)))
        if math.isfinite(span2) and span2 < 1.65 * cadence:
            # A reject squeezed inside a single normal interval gives span2 ~ 1.0 * cadence.
            squeeze = math.exp(-((max(0.0, span2 - 0.85 * cadence) / (0.45 * cadence)) ** 2))
            burst = max(burst, 0.85 * squeeze)
        skip_probs[m] = _BASE_SKIP_PROB + (_MAX_SKIP_PROB - _BASE_SKIP_PROB) * burst

    # Extract observed transition edges (direct lag-1, reject-bridged lag-2, and sparse phase lag).
    edges: list[tuple[float, int, int, float]] = []
    for m in range(1, m_len):
        d_prev = int(ref_divers[m - 1])
        d_curr = int(ref_divers[m])
        if d_prev >= 0 and d_curr >= 0:
            dt = float(node_times[m] - node_times[m - 1])
            if 0.2 * cadence <= dt <= 4.0 * cadence:
                edges.append((0.5 * (node_times[m - 1] + node_times[m]), d_prev, d_curr, 1.0))
        if m >= 2 and d_curr >= 0 and d_prev < 0:
            d_prev2 = int(ref_divers[m - 2])
            if d_prev2 >= 0:
                dt2 = float(node_times[m] - node_times[m - 2])
                if 0.2 * cadence <= dt2 <= 1.65 * cadence:
                    edges.append(
                        (0.5 * (node_times[m - 2] + node_times[m]), d_prev2, d_curr, 0.5)
                    )

    # Sparse phase-offset pseudo-edges (helps infer order when few anchors are adjacent).
    if conf_global > 0.25 and anchor_times.size >= 4:
        max_phase_lag = 2.5 * t_global + 1.5 * cadence
        for i in range(anchor_times.size - 1):
            right = int(
                np.searchsorted(anchor_times, anchor_times[i] + max_phase_lag, side="right")
            )
            di = int(anchor_divers[i])
            for j in range(i + 1, right):
                dj = int(anchor_divers[j])
                if di == dj:
                    continue
                dt = float(anchor_times[j] - anchor_times[i])
                for lap in (1, 2):
                    target_dt = lap * t_global + cadence
                    diff = abs(dt - target_dt)
                    if diff <= 0.45 * cadence:
                        w = (
                            0.25
                            * conf_global
                            * math.exp(-0.5 * lap)
                            * math.exp(-0.5 * (diff / (0.30 * cadence)) ** 2)
                        )
                        edges.append(
                            (0.5 * (anchor_times[i] + anchor_times[j]), di, dj, w)
                        )

    # Regularized EM (Baum-Welch) passes.
    soft_counts = np.zeros((num_divers, num_divers), dtype=float)
    init = np.full(n_states, 1.0 / n_states, dtype=float)
    for it in range(_EM_ITERS):
        trans = _build_transition_matrices(
            node_times, edges, soft_counts, num_divers, cadence, t_global
        )
        alpha, beta, _ = _forward_backward(trans, phi, ref_divers, skip_probs, lambda_skip)
        if it == _EM_ITERS - 1:
            break

        # Accumulate certainty-weighted expected real-to-real transitions between known divers.
        # Weighting by peak confidence prevents uncertain far-horizon steps from injecting
        # uniform noise into the transition matrix.
        next_soft = np.zeros((num_divers, num_divers), dtype=float)
        for m in range(1, m_len):
            gap = float(node_times[m] - node_times[m - 1])
            if gap < 0.25 * cadence or gap > 3.5 * cadence:
                continue
            d_curr = int(ref_divers[m])
            if d_curr >= 0 and int(ref_divers[m - 1]) >= 0:
                continue  # Already counted directly in observed edges.
            if d_curr >= 0:
                emit = np.zeros(n_states, dtype=float)
                emit[d_curr] = 1.0
                scale = 1.0
            else:
                emit = phi[m]
                scale = 1.0 - float(skip_probs[m])
            xi = (
                scale
                * alpha[m - 1, :, None]
                * trans[m]
                * (emit * beta[m])[None, :]
            )
            xi_sum = float(xi.sum())
            if xi_sum > 0.0 and math.isfinite(xi_sum):
                if d_curr < 0:
                    skip_mass = float(
                        skip_probs[m] * lambda_skip[m] * np.dot(alpha[m - 1], beta[m])
                    )
                    denom = xi_sum + skip_mass
                else:
                    denom = xi_sum
                if denom > 0.0:
                    xi_known = xi[:num_divers, :num_divers] / denom
                    peak = float(xi_known.max())
                    if peak > 0.35:
                        next_soft += 0.35 * peak * xi_known
        soft_counts = next_soft

    # Conditional distribution over the known roster for a real turn.
    result: dict[int, dict[int, float]] = {}
    for m in query_indices:
        prev_alpha = alpha[m - 1] if m > 0 else init
        incoming = prev_alpha @ trans[m]
        weights = incoming[:num_divers] * phi[m, :num_divers] * beta[m, :num_divers]
        total = float(weights.sum())
        if unknown is not None:
            extra = float(incoming[-1] * phi[m, -1] * beta[m, -1])
            if math.isfinite(total + extra) and total + extra > 0:
                unknown[node_ids[m]] = extra / (total + extra)
        if total <= 0.0 or not math.isfinite(total):
            fallback = phi[m, :num_divers]
            f_sum = float(fallback.sum())
            probs = (
                fallback / f_sum
                if f_sum > 0.0 and math.isfinite(f_sum)
                else np.full(num_divers, 1.0 / num_divers)
            )
        else:
            probs = weights / total
        # Normalize cleanly as Python floats summing to 1.
        prob_list = [float(p) for p in probs]
        s = sum(prob_list)
        prob_list = [p / s for p in prob_list]
        result[node_ids[m]] = {divers[k]: prob_list[k] for k in range(num_divers)}

    return result
