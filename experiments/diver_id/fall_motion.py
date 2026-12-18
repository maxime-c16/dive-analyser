"""Motion-only fall detector for springboard and platform diving windows.

Finds compact airborne trajectories following downward gravitational
acceleration in stationary-camera grayscale video without a person detector.
CPU-only.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

cv2.setNumThreads(min(3, max(1, cv2.getNumThreads())))

_REF_AREA = 270.0 * 480.0


@dataclass(slots=True)
class _Blob:
    frame: int
    cx: float
    cy: float
    w: float
    h: float
    area: float
    strength: float
    bg_noise: float
    shimmer: float
    near_giant: bool


def _align_frame_u8(
    frame: np.ndarray,
    bg_sub: np.ndarray,
    bg_iqr: float,
) -> tuple[np.ndarray, float]:
    """Align ``frame`` (uint8) luminance to background to cancel exposure/gain flicker."""
    f_sub = frame[::8, ::8].astype(np.float32)
    diff0 = f_sub - bg_sub
    b0 = float(np.median(diff0))
    mad0 = float(np.median(np.abs(diff0 - b0)))

    # Only run affine gain alignment when simple shift leaves noticeable global residual.
    if bg_iqr >= 12.0 and mad0 > 2.8:
        f_p20, f_p80 = np.percentile(f_sub, (20.0, 80.0))
        gain = float(f_p80 - f_p20) / bg_iqr
        if 0.45 <= gain <= 2.2 and abs(gain - 1.0) > 0.03:
            inv_gain = 1.0 / gain
            b1 = float(np.median(f_sub - gain * bg_sub))
            mad1 = float(np.median(np.abs((f_sub - b1) * inv_gain - bg_sub)))
            if mad1 < 0.85 * mad0:
                aligned = cv2.convertScaleAbs(frame, alpha=inv_gain, beta=-b1 * inv_gain)
                return aligned, 1.4826 * mad1

    if abs(b0) < 0.5:
        return frame, 1.4826 * mad0
    aligned = cv2.convertScaleAbs(frame, alpha=1.0, beta=-b0)
    return aligned, 1.4826 * mad0


def _is_giant_component(area: int, bw: int, bh: int, height: int, width: int) -> bool:
    """Identify massive foreground occluders (e.g., coach/face close to camera)."""
    if area > 0.065 * height * width:
        return True
    if bh > 0.40 * height:
        return True
    return bw > 0.48 * width and bh > 0.22 * height


def _compute_motion_blobs(
    gray: np.ndarray,
    fps: float,
    f0: int,
    f1: int,
) -> tuple[dict[int, list[_Blob]], np.ndarray]:
    """Extract compact moving foreground blobs for frames in ``[f0, f1)``."""
    n_frames, height, width = gray.shape
    scale = math.sqrt((height * width) / _REF_AREA)

    # Sample evenly across the entire clip for background and persistent shimmer/ripple maps.
    n_samples = min(n_frames, 25)
    sample_idx = np.linspace(0, n_frames - 1, n_samples).round().astype(int)
    samples = np.empty((n_samples, height, width), dtype=np.uint8)
    for k, fi in enumerate(sample_idx):
        samples[k] = cv2.GaussianBlur(gray[fi], (3, 3), 0)

    bg_u8 = np.median(samples, axis=0).astype(np.uint8)
    bg_sub = bg_u8[::8, ::8].astype(np.float32)
    bg_p20, bg_p80 = np.percentile(bg_sub, (20.0, 80.0))
    bg_iqr = float(bg_p80 - bg_p20)

    sample_diffs = np.empty((n_samples, height, width), dtype=np.uint8)
    for k in range(n_samples):
        al_s, _ = _align_frame_u8(samples[k], bg_sub, bg_iqr)
        sample_diffs[k] = cv2.absdiff(al_s, bg_u8)

    bg_noise = np.percentile(sample_diffs, 75, axis=0).astype(np.float32)
    # Spatially pooled flicker rate catches intermittent water glints that miss per-pixel p75.
    active_rate = (sample_diffs > 14).mean(axis=0).astype(np.float32)
    k_shimmer = max(9, int(round(19 * scale)) | 1)
    shimmer_map = cv2.GaussianBlur(active_rate, (k_shimmer, k_shimmer), 0)

    dt1 = max(1, round(fps / 15.0))
    dt2 = max(dt1 + 1, round(fps / 6.0))
    buf_start = max(0, f0 - dt2)
    buf_end = min(n_frames, f1 + dt2)

    aligned: dict[int, np.ndarray] = {}
    frame_mad: dict[int, float] = {}
    for fi in range(buf_start, buf_end):
        blurred = cv2.GaussianBlur(gray[fi], (3, 3), 0)
        al, mad = _align_frame_u8(blurred, bg_sub, bg_iqr)
        aligned[fi] = al
        frame_mad[fi] = mad

    kernel_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    min_area = max(5, round(8 * scale * scale))
    giant_pad = max(12.0, 18.0 * scale)

    static_thresh = np.clip(1.6 * bg_noise + 8.0 + 14.0 * shimmer_map, 12.0, 30.0)
    static_thresh_u8 = static_thresh.astype(np.uint8)
    bg_giant_thresh_half = np.maximum(22.0, 2.2 * bg_noise[::2, ::2] + 12.0).astype(np.uint8)
    half_h, half_w = bg_giant_thresh_half.shape

    blobs_by_frame: dict[int, list[_Blob]] = {}
    cached_bg_giants: list[tuple[int, int, int, int]] = []

    for fi in range(f0, f1):
        cur = aligned[fi]
        m_bg = cv2.absdiff(cur, bg_u8)

        # Zero-ghost symmetric temporal differences at short and medium lags.
        if fi - dt1 >= buf_start and fi + dt1 < buf_end:
            m1 = cv2.min(cv2.absdiff(cur, aligned[fi - dt1]), cv2.absdiff(cur, aligned[fi + dt1]))
        elif fi - dt1 >= buf_start:
            m1 = cv2.absdiff(cur, aligned[fi - dt1])
        elif fi + dt1 < buf_end:
            m1 = cv2.absdiff(cur, aligned[fi + dt1])
        else:
            m1 = m_bg

        if fi - dt2 >= buf_start and fi + dt2 < buf_end:
            m2 = cv2.min(cv2.absdiff(cur, aligned[fi - dt2]), cv2.absdiff(cur, aligned[fi + dt2]))
        elif fi - dt2 >= buf_start:
            m2 = cv2.absdiff(cur, aligned[fi - dt2])
        elif fi + dt2 < buf_end:
            m2 = cv2.absdiff(cur, aligned[fi + dt2])
        else:
            m2 = m1

        resp = cv2.min(m_bg, cv2.max(m1, m2))
        base_thresh = max(12.0, 3.6 * frame_mad[fi])
        if base_thresh >= 255.0:
            blobs_by_frame[fi] = []
            continue
        if base_thresh <= 12.5:
            mask = (resp > static_thresh_u8).astype(np.uint8)
        else:
            thresh_u8 = np.maximum(np.uint8(min(255, int(base_thresh))), static_thresh_u8)
            mask = (resp > thresh_u8).astype(np.uint8)

        if int(mask.sum()) < min_area:
            blobs_by_frame[fi] = []
            continue

        # Detect giant foreground occluders (e.g., stationary coach waving an arm) every 2nd frame at half res.
        if (fi - f0) % 2 == 0:
            cached_bg_giants = []
            bg_mask_half = (m_bg[::2, ::2] > bg_giant_thresh_half).astype(np.uint8)
            if int(bg_mask_half.sum()) > int(0.05 * half_h * half_w):
                n_bg, _, bg_stats, _ = cv2.connectedComponentsWithStats(bg_mask_half, connectivity=8)
                for lbl in range(1, n_bg):
                    ba = int(bg_stats[lbl, cv2.CC_STAT_AREA]) * 4
                    bw = int(bg_stats[lbl, cv2.CC_STAT_WIDTH]) * 2
                    bh = int(bg_stats[lbl, cv2.CC_STAT_HEIGHT]) * 2
                    if _is_giant_component(ba, bw, bh, height, width):
                        bx0 = int(bg_stats[lbl, cv2.CC_STAT_LEFT]) * 2
                        by0 = int(bg_stats[lbl, cv2.CC_STAT_TOP]) * 2
                        cached_bg_giants.append((bx0, by0, bx0 + bw, by0 + bh))
        giant_boxes = list(cached_bg_giants)

        closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel_close)
        n_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(closed, connectivity=8)

        raw_cands: list[tuple[float, int, int, int, int, int]] = []

        for lbl in range(1, n_labels):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            x0 = int(stats[lbl, cv2.CC_STAT_LEFT])
            y0 = int(stats[lbl, cv2.CC_STAT_TOP])
            if _is_giant_component(area, bw, bh, height, width):
                giant_boxes.append((x0, y0, x0 + bw, y0 + bh))
                continue
            if area < min_area:
                continue
            raw_cands.append((float(area), lbl, x0, y0, bw, bh))

        if len(raw_cands) > 36:
            raw_cands.sort(key=lambda t: t[0], reverse=True)
            raw_cands = raw_cands[:36]

        frame_blobs: list[_Blob] = []
        for _, lbl, x0, y0, bw, bh in raw_cands:
            sub_mask = (labels[y0 : y0 + bh, x0 : x0 + bw] == lbl) & (mask[y0 : y0 + bh, x0 : x0 + bw] > 0)
            raw_area = int(sub_mask.sum())
            if raw_area < max(4, min_area // 2):
                continue

            sub_resp = resp[y0 : y0 + bh, x0 : x0 + bw]
            ys, xs = np.nonzero(sub_mask)
            w_vals = sub_resp[ys, xs].astype(np.float64)
            w_sum = float(w_vals.sum())
            if w_sum <= 0.0:
                cx, cy = float(centroids[lbl, 0]), float(centroids[lbl, 1])
                strength = 0.0
            else:
                cx = x0 + float((xs * w_vals).sum() / w_sum)
                cy = y0 + float((ys * w_vals).sum() / w_sum)
                strength = w_sum / raw_area

            iy = min(height - 1, max(0, round(cy)))
            ix = min(width - 1, max(0, round(cx)))
            local_noise = float(bg_noise[iy, ix])
            local_shimmer = float(shimmer_map[iy, ix])

            near_giant = any(
                (gx0 - giant_pad) <= cx <= (gx1 + giant_pad) and (gy0 - giant_pad) <= cy <= (gy1 + giant_pad)
                for gx0, gy0, gx1, gy1 in giant_boxes
            )
            frame_blobs.append(
                _Blob(
                    frame=fi,
                    cx=cx,
                    cy=cy,
                    w=float(bw),
                    h=float(bh),
                    area=float(raw_area),
                    strength=strength,
                    bg_noise=local_noise,
                    shimmer=local_shimmer,
                    near_giant=near_giant,
                )
            )

        if len(frame_blobs) > 28:
            frame_blobs.sort(key=lambda b: b.area * b.strength, reverse=True)
            frame_blobs = frame_blobs[:28]
        blobs_by_frame[fi] = frame_blobs

    return blobs_by_frame, shimmer_map


def _build_tracklets(
    blobs_by_frame: dict[int, list[_Blob]],
    f0: int,
    f1: int,
    fps: float,
    height: int,
    width: int,
) -> list[list[_Blob]]:
    """Link per-frame blobs into multi-target tracklets via motion prediction."""
    scale = math.sqrt((height * width) / _REF_AREA)
    max_gap = max(2, round(0.12 * fps))
    step_scale = 30.0 / max(fps, 1.0)
    max_ay_per_frame2 = 0.0045 * height * (step_scale * step_scale)

    active: list[list[_Blob]] = []
    finished: list[list[_Blob]] = []

    for fi in range(f0, f1):
        still_active: list[list[_Blob]] = []
        for tr in active:
            if fi - tr[-1].frame > max_gap:
                if len(tr) >= 5:
                    finished.append(tr)
            else:
                still_active.append(tr)
        active = still_active

        blobs = blobs_by_frame.get(fi, [])
        if not blobs:
            continue

        if not active:
            for b in blobs:
                active.append([b])
            continue

        n_tr = len(active)
        n_bl = len(blobs)
        big = 1e6
        cost = np.full((n_tr, n_bl), big, dtype=np.float64)

        for i, tr in enumerate(active):
            last = tr[-1]
            gap = fi - last.frame
            size = max(math.sqrt(last.w * last.h), 8.0 * scale)

            if len(tr) == 1:
                px, py = last.cx, last.cy
                gate_x = max(13.0 * scale, 0.038 * width) * (1.0 + 0.5 * (gap - 1)) * step_scale
                gate_up = max(16.0 * scale, 0.042 * height) * gap * step_scale
                gate_dn = max(24.0 * scale, 0.058 * height) * gap * step_scale
                for j, b in enumerate(blobs):
                    dx = b.cx - px
                    dy = b.cy - py
                    if abs(dx) > gate_x or dy < -gate_up or dy > gate_dn:
                        continue
                    ratio = b.area / max(last.area, 1.0)
                    if ratio < 0.20 or ratio > 5.0:
                        continue
                    cost[i, j] = math.hypot(dx / gate_x, dy / gate_dn) + 0.20 * abs(math.log(ratio))
            else:
                prev = tr[-2]
                dt_last = max(1, last.frame - prev.frame)
                vx = (last.cx - prev.cx) / dt_last
                vy = (last.cy - prev.cy) / dt_last
                ay = 0.0
                if len(tr) >= 4:
                    p0 = tr[-4]
                    dt_prev = max(1, prev.frame - p0.frame)
                    vy_prev = (prev.cy - p0.cy) / dt_prev
                    dt_mid = 0.5 * (dt_last + dt_prev)
                    ay = float(np.clip((vy - vy_prev) / max(dt_mid, 1.0), -0.5 * max_ay_per_frame2, max_ay_per_frame2))
                    vx = (last.cx - p0.cx) / max(1, last.frame - p0.frame)

                px = last.cx + vx * gap
                py = last.cy + vy * gap + 0.5 * ay * gap * gap
                gate = max(11.0 * scale, 0.70 * size, 0.025 * height) * (1.0 + 0.4 * (gap - 1)) * max(1.0, step_scale)
                for j, b in enumerate(blobs):
                    dist = math.hypot(b.cx - px, b.cy - py)
                    if dist > gate:
                        continue
                    ratio = b.area / max(last.area, 1.0)
                    if ratio < 0.16 or ratio > 6.0:
                        continue
                    cost[i, j] = dist / gate + 0.20 * abs(math.log(ratio))

        row_ind, col_ind = linear_sum_assignment(cost)
        matched_blobs: set[int] = set()
        for r, c in zip(row_ind, col_ind, strict=True):
            if cost[r, c] < big * 0.5:
                active[r].append(blobs[c])
                matched_blobs.add(c)

        for j, b in enumerate(blobs):
            if j not in matched_blobs:
                active.append([b])

    for tr in active:
        if len(tr) >= 5:
            finished.append(tr)
    return finished


def _fit_parabola(pts: list[_Blob], fps: float) -> tuple[np.ndarray, np.ndarray, float, float, float]:
    """Fit x(dt) = x0 + vx*dt and y(dt) = y0 + vy0*dt + 0.5*ay*dt^2 robustly."""
    t0 = pts[0].frame / fps
    ts = np.array([p.frame / fps - t0 for p in pts], dtype=np.float64)
    xs = np.array([p.cx for p in pts], dtype=np.float64)
    ys = np.array([p.cy for p in pts], dtype=np.float64)

    def _solve(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        tm, xm, ym = ts[mask], xs[mask], ys[mask]
        ax = np.column_stack((np.ones_like(tm), tm))
        cx, *_ = np.linalg.lstsq(ax, xm, rcond=None)
        ay_mat = np.column_stack((np.ones_like(tm), tm, 0.5 * tm * tm))
        cy, *_ = np.linalg.lstsq(ay_mat, ym, rcond=None)
        return cx, cy

    mask = np.ones(len(pts), dtype=bool)
    cx, cy = _solve(mask)

    if len(pts) >= 8:
        rx = np.abs(xs - (cx[0] + cx[1] * ts))
        ry = np.abs(ys - (cy[0] + cy[1] * ts + 0.5 * cy[2] * ts * ts))
        err = np.hypot(rx, ry)
        med_err = float(np.median(err))
        inliers = err <= max(3.5, 3.0 * med_err)
        if int(inliers.sum()) >= 5 and int(inliers.sum()) < len(pts):
            cx, cy = _solve(inliers)

    rx_all = xs - (cx[0] + cx[1] * ts)
    ry_all = ys - (cy[0] + cy[1] * ts + 0.5 * cy[2] * ts * ts)
    rmse_x = float(np.sqrt(np.mean(rx_all * rx_all)))
    rmse_y = float(np.sqrt(np.mean(ry_all * ry_all)))
    p90_err = float(np.percentile(np.hypot(rx_all, ry_all), 90))
    return cx, cy, rmse_x, rmse_y, p90_err


def _extract_arc_segments(track: list[_Blob], fps: float, height: int) -> list[list[_Blob]]:
    """Extract downward-falling sub-segments (excluding approach walk and post-entry splash)."""
    n = len(track)
    if n < 5:
        return []

    ys = [p.cy for p in track]
    ts = [p.frame / fps for p in track]

    segments: list[list[_Blob]] = []
    i = 0
    while i < n - 4:
        if ys[i + 1] - ys[i] < -2.0:
            i += 1
            continue
        j = i + 1
        stalls = 0
        slow_steps = 0
        sum_w = track[i].w
        sum_area = track[i].area
        while j < n:
            dy = ys[j] - ys[j - 1]
            dt = max(ts[j] - ts[j - 1], 1e-3)
            if dy < -3.0:
                break
            if dy < 0.5:
                stalls += 1
                if stalls >= 3 and j - i >= 4:
                    break
            else:
                stalls = 0
            cnt = j - i
            if cnt >= 4:
                avg_w = sum_w / cnt
                avg_area = sum_area / cnt
                prev_vy = (ys[j - 1] - ys[max(i, j - 3)]) / max(ts[j - 1] - ts[max(i, j - 3)], 1e-3)
                cur_vy = dy / dt
                # Stop on splash explosion or sustained water-impact deceleration (allow 1-frame open-out).
                if track[j].w > 2.3 * avg_w and track[j].area > 2.8 * avg_area:
                    break
                if prev_vy > 0.22 * height and cur_vy < 0.20 * prev_vy:
                    slow_steps += 1
                    if slow_steps >= 2:
                        break
                else:
                    slow_steps = 0
            sum_w += track[j].w
            sum_area += track[j].area
            j += 1

        seg_end = j
        while seg_end - i >= 4 and ys[seg_end - 1] - ys[seg_end - 2] < 0.5:
            seg_end -= 1

        if seg_end - i >= 4 and (ys[seg_end - 1] - ys[i]) >= 0.04 * height:
            # Attach preceding upward jump arc if directly continuous with this descent.
            seg_start = i
            k = i - 1
            y_apex_approx = ys[i]
            body_eq = float(np.median([math.sqrt(p.w * p.h) for p in track[i:seg_end]]))
            max_up_rise = max(0.11 * height, 1.6 * body_eq)
            max_up_gap = max(2, round(0.07 * fps))
            while k >= 0 and ts[i] - ts[k] <= 0.60:
                if ys[k] < ys[k + 1] - 3.0:
                    break
                if ys[k] - y_apex_approx > max_up_rise:
                    break
                if track[k + 1].frame - track[k].frame > max_up_gap:
                    break
                seg_start = k
                k -= 1
            segments.append(track[seg_start:seg_end])
            i = seg_end
        else:
            i += 1

    return segments


def _recollect_along_parabola(
    seed: list[_Blob],
    blobs_by_frame: dict[int, list[_Blob]],
    f0: int,
    f1: int,
    fps: float,
    height: int,
    width: int,
) -> list[_Blob]:
    """Fill internal gaps and tightly extend airborne arc without overshooting into water ripples."""
    scale = math.sqrt((height * width) / _REF_AREA)
    cx, cy, _, _, _ = _fit_parabola(seed, fps)
    if cy[2] <= 0.03 * height:
        return seed

    t0_ref = seed[0].frame / fps
    med_size = float(np.median([math.sqrt(p.w * p.h) for p in seed]))
    med_w = float(np.median([p.w for p in seed]))
    med_h = float(np.median([p.h for p in seed]))
    med_area = float(np.median([p.area for p in seed]))
    med_str = float(np.median([p.strength for p in seed]))

    inner_gate = max(9.0 * scale, 0.55 * med_size, 0.020 * height)
    back_gate = max(6.5 * scale, 0.38 * med_size, 0.015 * height)
    fwd_gate = max(9.0 * scale, 0.50 * med_size, 0.020 * height)
    back_max_gap = max(1, round(0.04 * fps))
    fwd_max_gap = max(2, round(0.07 * fps))

    by_frame: dict[int, _Blob] = {p.frame: p for p in seed}

    def _predict(fi: int) -> tuple[float, float, float]:
        dt = fi / fps - t0_ref
        x_hat = float(cx[0] + cx[1] * dt)
        y_hat = float(cy[0] + cy[1] * dt + 0.5 * cy[2] * dt * dt)
        vy_hat = float(cy[1] + cy[2] * dt)
        return x_hat, y_hat, vy_hat

    # 1. Fill internal gaps between seed start and end.
    for fi in range(seed[0].frame + 1, seed[-1].frame):
        if fi in by_frame:
            continue
        x_hat, y_hat, _ = _predict(fi)
        best_b, best_d = None, inner_gate
        for b in blobs_by_frame.get(fi, []):
            d = math.hypot(b.cx - x_hat, b.cy - y_hat)
            if d < best_d and 0.16 * med_area <= b.area <= 4.0 * med_area:
                best_b, best_d = b, d
        if best_b is not None:
            by_frame[fi] = best_b

    # Compute seed apex and tight vertical bound so backward extension stops right at board takeoff.
    dt_apex_seed = float(np.clip(-cy[1] / max(cy[2], 1e-6), 0.0, (seed[-1].frame - seed[0].frame) / fps))
    y_apex_seed = float(cy[0] + cy[1] * dt_apex_seed + 0.5 * cy[2] * dt_apex_seed * dt_apex_seed)
    y_end_seed = seed[-1].cy
    max_takeoff_y = min(y_end_seed - 0.04 * height, y_apex_seed + max(0.11 * height, 1.5 * med_size))

    # 2. Extend backward tightly through upward jump arc (stop at board edge).
    cur_first = seed[0].frame
    missed = 0
    max_back = max(f0, cur_first - round(0.55 * fps))
    for fi in range(cur_first - 1, max_back - 1, -1):
        x_hat, y_hat, vy_hat = _predict(fi)
        if not (0 <= x_hat < width and 0 <= y_hat < height):
            break
        if vy_hat < -1.5 * height or y_hat > max_takeoff_y:
            break
        best_b, best_d = None, back_gate
        for b in blobs_by_frame.get(fi, []):
            if not (0.25 * med_area <= b.area <= 2.8 * med_area):
                continue
            if b.h < 0.40 * med_h:
                continue
            d = math.hypot(b.cx - x_hat, b.cy - y_hat)
            if d < best_d:
                best_b, best_d = b, d
        if best_b is None:
            missed += 1
            if missed > back_max_gap:
                break
        else:
            missed = 0
            by_frame[fi] = best_b
            if len(by_frame) % 3 == 0:
                pts_now = [by_frame[k] for k in sorted(by_frame)]
                cx_new, cy_new, _, rmse_y, _ = _fit_parabola(pts_now, fps)
                if cy_new[2] > 0.05 * height and rmse_y < max(6.0 * scale, 0.028 * height):
                    t0_ref = pts_now[0].frame / fps
                    cx, cy = cx_new, cy_new

    # 3. Extend forward toward water entry using predicted free-fall speed (bridges brief glares, stops at splash).
    cur_last = seed[-1].frame
    last_y = seed[-1].cy
    last_fi = cur_last
    missed = 0
    fwd_added: list[_Blob] = []
    max_fwd = min(f1 - 1, cur_last + round(0.35 * fps))
    for fi in range(cur_last + 1, max_fwd + 1):
        x_hat, y_hat, vy_hat = _predict(fi)
        if not (0 <= x_hat < width and 0 <= y_hat < height):
            break
        if vy_hat <= 0.0:
            break
        dt_step = (fi - last_fi) / fps
        min_dy = max(0.5, 0.15 * vy_hat * dt_step)
        best_b, best_d = None, fwd_gate
        for b in blobs_by_frame.get(fi, []):
            if b.cy < last_y + min_dy:
                continue
            if b.w > 2.3 * med_w or b.area > 3.2 * med_area or b.area < 0.14 * med_area:
                continue
            if b.h < 0.28 * med_h:
                continue
            if b.shimmer > 0.14 and b.strength < 0.50 * med_str:
                continue
            d = math.hypot(b.cx - x_hat, b.cy - y_hat)
            if d < best_d:
                best_b, best_d = b, d
        if best_b is None:
            missed += 1
            if missed > fwd_max_gap:
                break
        else:
            missed = 0
            fwd_added.append(best_b)
            last_y = best_b.cy
            last_fi = fi

    # Only keep a forward extension across a >=2-frame gap if confirmed by >=2 descending frames.
    if fwd_added:
        first_gap = fwd_added[0].frame - cur_last
        if first_gap <= 1 or len(fwd_added) >= 2:
            for b in fwd_added:
                by_frame[b.frame] = b

    pts = [by_frame[k] for k in sorted(by_frame)]

    # Trim any outlier / splash / shimmer tail or isolated head points.
    max_end_gap = max(2, round(0.07 * fps))
    while len(pts) >= 6:
        gap_tail = pts[-1].frame - pts[-2].frame
        cx_f, cy_f, _, _, _ = _fit_parabola(pts[:-1], fps)
        t0_f = pts[0].frame / fps
        dt_end = pts[-1].frame / fps - t0_f
        y_pred_end = float(cy_f[0] + cy_f[1] * dt_end + 0.5 * cy_f[2] * dt_end * dt_end)
        if (
            (y_pred_end - pts[-1].cy) > max(7.5 * scale, 0.38 * med_size)
            or (pts[-1].w > 2.1 * med_w and pts[-1].area > 2.8 * med_area)
            or (gap_tail >= max_end_gap and (pts[-1].shimmer > 0.10 or pts[-1].area < 0.35 * med_area))
        ):
            pts.pop()
        else:
            break

    while len(pts) >= 6:
        gap_head = pts[1].frame - pts[0].frame
        if gap_head >= max_end_gap and (pts[0].shimmer > 0.10 or pts[0].area < 0.35 * med_area):
            pts.pop(0)
        else:
            break

    return pts


def _measure_splash_bonus(
    entry_x: float,
    entry_y: float,
    end_frame: int,
    body_size: float,
    blobs_by_frame: dict[int, list[_Blob]],
    fps: float,
    height: int,
    width: int,
) -> float:
    """Soft bonus [0, 1] for post-entry splash activity near the water entry point."""
    f_start = end_frame + max(1, round(0.05 * fps))
    f_end = end_frame + max(3, round(0.35 * fps))
    rx = max(18.0, 1.6 * body_size, 0.075 * width)
    ry_up = max(22.0, 1.8 * body_size, 0.075 * height)
    ry_dn = max(12.0, 1.0 * body_size, 0.035 * height)

    hit_frames = 0
    total_frames = max(1, f_end - f_start + 1)
    for fi in range(f_start, f_end + 1):
        for b in blobs_by_frame.get(fi, []):
            if abs(b.cx - entry_x) <= rx and (entry_y - ry_up) <= b.cy <= (entry_y + ry_dn):
                hit_frames += 1
                break
    return min(1.0, hit_frames / max(2.0, 0.45 * total_frames))


def _measure_local_clutter(
    pts: list[_Blob],
    blobs_by_frame: dict[int, list[_Blob]],
    radius: float,
) -> float:
    """Mean count of *other* moving blobs near the trajectory in the same frames."""
    counts = []
    r2 = radius * radius
    for p in pts:
        c = 0
        for b in blobs_by_frame.get(p.frame, []):
            if b is p:
                continue
            dx = b.cx - p.cx
            dy = b.cy - p.cy
            if dx * dx + dy * dy <= r2:
                c += 1
        counts.append(c)
    return float(np.mean(counts)) if counts else 0.0


def _score_candidate(
    pts: list[_Blob],
    fps: float,
    height: int,
    width: int,
    blobs_by_frame: dict[int, list[_Blob]],
    target: float | None,
    tolerance: float,
) -> dict | None:
    """Validate physical kinematics of a candidate fall and compute its confidence score."""
    min_pts = max(6, round(0.18 * fps))
    if len(pts) < min_pts:
        return None

    t0 = pts[0].frame / fps
    t1 = pts[-1].frame / fps
    dur = t1 - t0
    if dur < 0.17 or dur > 2.2:
        return None

    if target is not None and abs(t1 - target) > tolerance:
        return None

    cx, cy, rmse_x, rmse_y, p90_err = _fit_parabola(pts, fps)
    ay = float(cy[2])
    vy0 = float(cy[1])
    vy_end = float(vy0 + ay * dur)

    scale = math.sqrt((height * width) / _REF_AREA)
    body_size = max(5.5 * scale, float(np.median([math.sqrt(p.w * p.h) for p in pts])))
    med_w = float(np.median([p.w for p in pts]))
    med_h = float(np.median([p.h for p in pts]))
    med_area = float(np.median([p.area for p in pts]))

    if ay <= 1e-6:
        return None
    dt_apex = float(np.clip(-vy0 / ay, 0.0, dur))

    y_apex = float(cy[0] + vy0 * dt_apex + 0.5 * ay * dt_apex * dt_apex)
    y_start = float(cy[0])
    y_end = float(cy[0] + vy0 * dur + 0.5 * ay * dur * dur)
    x_start = float(cx[0])
    x_end = float(cx[0] + cx[1] * dur)

    drop_px = y_end - y_apex
    fall_dur = dur - dt_apex
    if drop_px <= 0.0 or fall_dur < 0.15:
        return None

    drop_norm = drop_px / height
    drop_bodies = drop_px / body_size
    ay_norm = ay / height
    ay_bodies = ay / body_size
    vy_end_norm = vy_end / height
    vy_end_bodies = vy_end / body_size

    # Hard physical gates: reject walking, stairs, ripples, arm twitches.
    if drop_norm < 0.048 or drop_bodies < 1.35:
        return None
    # Reject tiny motions confined to the bottom 12% of the frame (foreground hands/railing/water edge).
    if y_apex > 0.88 * height and drop_norm < 0.12:
        return None
    if ay_norm < 0.085 or ay_norm > 6.5 or ay_bodies < 1.6:
        return None
    if vy_end_norm < 0.22 or vy_end_bodies < 2.5:
        return None

    vy_at_descent_start = max(0.0, vy0)
    if vy_end - vy_at_descent_start < max(0.085 * height, 1.0 * body_size):
        return None

    # Reject flat horizontal water-ripple slivers (e.g., 13x6 px glints).
    if med_h < 8.5 * scale and med_w > 1.25 * med_h:
        return None

    # Compare quadratic fit vs constant-velocity linear fit.
    ts = np.array([p.frame / fps - t0 for p in pts], dtype=np.float64)
    ys = np.array([p.cy for p in pts], dtype=np.float64)
    lin_a = np.column_stack((np.ones_like(ts), ts))
    c_lin, *_ = np.linalg.lstsq(lin_a, ys, rcond=None)
    rmse_y_lin = float(np.sqrt(np.mean((ys - (c_lin[0] + c_lin[1] * ts)) ** 2)))

    rmse_y_rel = rmse_y / max(drop_px, body_size)
    rmse_x_rel = rmse_x / max(drop_px, body_size)
    if rmse_y_rel > 0.095 or rmse_x_rel > 0.10:
        return None
    if rmse_x > max(7.0 * scale, 0.55 * body_size, 0.048 * width):
        return None
    if rmse_y > max(7.0 * scale, 0.55 * body_size, 0.034 * height):
        return None
    if p90_err > max(12.0 * scale, 0.95 * body_size, 0.058 * height):
        return None

    sagitta = 0.125 * ay * dur * dur
    if rmse_y > 0.82 * rmse_y_lin and sagitta < 5.0 * scale:
        return None

    dx_total = abs(x_end - x_start)
    drift_ratio = dx_total / max(drop_px, 1.0)
    if drift_ratio > 1.25:
        return None

    # Temporal continuity: real divers are visible on almost every consecutive frame.
    expected_frames = max(1.0, dur * fps + 1.0)
    coverage = len(pts) / expected_frames
    adj_thresh = max(1, round(fps / 25.0))
    adj_steps = sum(1 for a, b in zip(pts, pts[1:], strict=False) if (b.frame - a.frame) <= adj_thresh)
    adj_frac = adj_steps / max(1, len(pts) - 1)
    if coverage < 0.50 or adj_frac < 0.45:
        return None

    # Reject small/sparse accidental ripple chains inside dense shimmering water clutter,
    # while still keeping real divers whose flights are viewed against pool water.
    sorted_by_y = sorted(pts, key=lambda p: p.cy)
    top_half = sorted_by_y[: max(2, len(pts) // 2)]
    top_shimmer = float(np.median([p.shimmer for p in top_half]))
    clutter = _measure_local_clutter(pts, blobs_by_frame, radius=48.0 * scale)
    if top_shimmer > 0.02 and clutter >= 1.2:
        is_small_ripple = med_h < 10.5 * scale or med_area < 45.0 * scale * scale
        if is_small_ripple and (coverage < 0.85 or adj_frac < 0.82 or clutter >= 2.0):
            return None

    # Reject foreground occluder arm/shoulder fragments (e.g., coach standing in front of camera).
    giant_frac = float(np.mean([1.0 if p.near_giant else 0.0 for p in pts]))
    if giant_frac > 0.40:
        return None

    # Monotonicity during the falling portion.
    fall_pts = [p for p in pts if (p.frame / fps - t0) >= dt_apex - 1e-6]
    if len(fall_pts) < 4:
        return None
    down_steps = sum(1 for a, b in zip(fall_pts, fall_pts[1:], strict=False) if b.cy >= a.cy - 1.5)
    mono = down_steps / max(1, len(fall_pts) - 1)
    if mono < 0.78:
        return None

    # Smooth sub-scores in [0, 1].
    s_accel = min(1.0, ay_norm / 0.35) * min(1.0, ay_bodies / 5.5)
    if ay_norm > 2.5:
        s_accel *= math.exp(-0.5 * (ay_norm - 2.5))

    quad_gain = max(0.0, 1.0 - (rmse_y / max(rmse_y_lin, 1e-6)) ** 2)
    s_curv = min(1.0, 0.5 * quad_gain + 0.5 * min(1.0, sagitta / max(8.0 * scale, 0.025 * height)))

    s_speed = min(1.0, vy_end_norm / 0.55) * min(1.0, vy_end_bodies / 5.0)
    s_drop = min(1.0, drop_norm / 0.16) * min(1.0, drop_bodies / 3.2)
    s_fit = math.exp(-11.0 * rmse_y_rel) * math.exp(-8.5 * rmse_x_rel)
    s_cov = min(1.0, coverage / 0.82) * min(1.0, adj_frac / 0.80) * min(1.0, len(pts) / 14.0)
    s_drift = 1.0 if drift_ratio <= 0.65 else max(0.25, 1.0 - (drift_ratio - 0.65) / 0.85)

    splash = _measure_splash_bonus(x_end, y_end, pts[-1].frame, body_size, blobs_by_frame, fps, height, width)

    s_clean = 1.0
    if top_shimmer > 0.05 and clutter > 1.2:
        s_clean *= max(0.55, 1.0 - 0.12 * (clutter - 1.2))
    if giant_frac > 0.12:
        s_clean *= max(0.45, 1.0 - 1.4 * (giant_frac - 0.12))
    if len(pts) < round(0.30 * fps) and splash < 0.25:
        s_clean *= 0.82

    raw_score = (
        0.20 * s_accel
        + 0.15 * s_curv
        + 0.18 * s_speed
        + 0.16 * s_drop
        + 0.15 * s_fit
        + 0.10 * s_cov
        + 0.06 * splash
    )
    score = raw_score * s_drift * s_clean

    if target is not None and tolerance > 0:
        time_err = abs(t1 - target) / tolerance
        score *= 1.0 - 0.15 * (time_err * time_err)

    takeoff_x = float(np.clip(0.5 * (x_start + pts[0].cx), 0.0, width - 1.0))
    takeoff_y = float(np.clip(0.5 * (y_start + pts[0].cy), 0.0, height - 1.0))
    entry_x = float(np.clip(0.5 * (x_end + pts[-1].cx), 0.0, width - 1.0))
    entry_y = float(np.clip(0.5 * (y_end + pts[-1].cy), 0.0, height - 1.0))

    return {
        "score": round(float(score), 4),
        "start": round(float(t0), 4),
        "end": round(float(t1), 4),
        "points": [
            [
                round(float(p.frame / fps), 4),
                round(float(p.cx), 2),
                round(float(p.cy), 2),
                round(float(p.w), 2),
                round(float(p.h), 2),
            ]
            for p in pts
        ],
        "takeoff": [round(takeoff_x, 2), round(takeoff_y, 2)],
        "entry": [round(entry_x, 2), round(entry_y, 2)],
        "ambiguous": False,
    }


def _deduplicate(candidates: list[dict], width: int, height: int) -> list[dict]:
    """Non-maximum suppression in space-time; preserves simultaneous dives on different boards."""
    candidates.sort(key=lambda c: c["score"], reverse=True)
    kept: list[dict] = []
    for cand in candidates:
        dup = False
        c_pts = {round(p[0], 3): (p[1], p[2]) for p in cand["points"]}
        for prev in kept:
            overlap_t = min(cand["end"], prev["end"]) - max(cand["start"], prev["start"])
            if overlap_t <= 0.0:
                continue
            p_pts = {round(p[0], 3): (p[1], p[2]) for p in prev["points"]}
            common = set(c_pts) & set(p_pts)
            if common:
                dists = [math.hypot(c_pts[t][0] - p_pts[t][0], c_pts[t][1] - p_pts[t][1]) for t in common]
                if float(np.median(dists)) < 0.09 * max(width, height):
                    dup = True
                    break
            entry_d = math.hypot(cand["entry"][0] - prev["entry"][0], cand["entry"][1] - prev["entry"][1])
            take_d = math.hypot(cand["takeoff"][0] - prev["takeoff"][0], cand["takeoff"][1] - prev["takeoff"][1])
            if entry_d < 0.08 * max(width, height) and take_d < 0.10 * max(width, height):
                dup = True
                break
        if not dup:
            kept.append(cand)
    return kept


def find_falls(
    gray: np.ndarray,
    fps: float,
    target: float | None = None,
    tolerance: float = 0.6,
) -> list[dict]:
    """Find candidate diver falls in a grayscale video array ``(T, H, W)``."""
    arr = np.asarray(gray)
    if arr.ndim != 3:
        raise ValueError(f"Expected 3D grayscale array (T, H, W), got shape {arr.shape}")
    n_frames, height, width = arr.shape
    if n_frames < 5 or fps <= 0:
        return []

    if target is not None:
        f0 = max(0, int(math.floor((target - tolerance - 2.3) * fps)))
        f1 = min(n_frames, int(math.ceil((target + tolerance + 0.5) * fps)) + 1)
    else:
        f0, f1 = 0, n_frames

    if f1 - f0 < 5:
        return []

    blobs_by_frame, _ = _compute_motion_blobs(arr, fps, f0, f1)
    tracklets = _build_tracklets(blobs_by_frame, f0, f1, fps, height, width)

    candidates: list[dict] = []
    for tr in tracklets:
        for seg in _extract_arc_segments(tr, fps, height):
            refined = _recollect_along_parabola(seg, blobs_by_frame, f0, f1, fps, height, width)
            cand = _score_candidate(refined, fps, height, width, blobs_by_frame, target, tolerance)
            if cand is not None:
                candidates.append(cand)

    kept = _deduplicate(candidates, width, height)

    for i, cand in enumerate(kept):
        competing = any(
            j != i
            and abs(other["end"] - cand["end"]) <= max(1.0, 2.0 * tolerance)
            and other["score"] >= 0.72 * cand["score"]
            for j, other in enumerate(kept)
        )
        cand["ambiguous"] = bool(competing or cand["score"] < 0.45)

    return kept


def decode_gray(video_path: Path, fps: float = 30.0, width: int = 270, height: int = 480) -> np.ndarray:
    """Decode ``video_path`` to a display-oriented uint8 grayscale array ``(T, H, W)``."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-threads",
        "3",
        "-i",
        str(video_path),
        "-vf",
        f"fps={fps:g},scale={width}:{height}",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    frame_bytes = width * height
    n_frames = len(raw) // frame_bytes
    if n_frames == 0:
        return np.empty((0, height, width), dtype=np.uint8)
    return np.frombuffer(raw[: n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, height, width)


def main() -> None:
    parser = argparse.ArgumentParser(description="Find diver falls in a video using motion alone.")
    parser.add_argument("video", type=Path, help="Input video file")
    parser.add_argument("--target", type=float, default=None, help="Expected fall end time in seconds")
    parser.add_argument("--fps", type=float, default=30.0, help="Decode frame rate (default: 30)")
    parser.add_argument("--tolerance", type=float, default=0.6, help="Target end-time tolerance in seconds")
    args = parser.parse_args()

    gray = decode_gray(args.video, fps=args.fps)
    results = find_falls(gray, fps=args.fps, target=args.target, tolerance=args.tolerance)
    print(json.dumps(results))


if __name__ == "__main__":
    main()
