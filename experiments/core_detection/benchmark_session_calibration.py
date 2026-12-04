"""Measure detector revisions against private, partially triaged session windows.

The labels JSON maps recording IDs to duration, etag and a labels array. Each
label has triage_status, start_s, end_s, and optional t_s, trimmed_start_s,
trimmed_end_s, source_etag. Export data stays outside Git. Each variant folder
contains one <recording ID>.json per run with the detector's camera/events
output, or {"status": "unsupported"} for exit code 2.
"""

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment


def labels_for(recording, status):
    return [
        row for row in recording["labels"]
        if row["triage_status"] == status
        and row.get("source_etag") in (None, recording.get("etag"))
    ]


def match(labels, times, tolerance):
    if not labels or not len(times):
        return {}
    # Typed event points compare one-to-one. Older imported clips have only
    # windows, so check that the new proposal window contains their midpoint.
    valid = []
    cost = []
    for row in labels:
        if row.get("t_s") is not None:
            timestamp = float(row["t_s"])
            distance = np.abs(times - timestamp)
            valid.append(distance <= tolerance)
        else:
            start = row["trimmed_start_s"] if row.get("trimmed_start_s") is not None else row["start_s"]
            end = row["trimmed_end_s"] if row.get("trimmed_end_s") is not None else row["end_s"]
            timestamp = (start + end) / 2
            distance = np.abs(times - timestamp)
            # The production proposal window is [time - 4, time + 2].
            valid.append((times >= timestamp - 2) & (times <= timestamp + 4))
        cost.append(distance)
    admissible = np.asarray(valid)
    # A missed association costs more than all admissible associations together.
    rows, columns = linear_sum_assignment(np.where(admissible, cost, 10 * (1 + len(labels))))
    return {i: j for i, j in zip(rows, columns) if admissible[i, j]}


def replay_filter(events, mode):
    results = []
    for time, score, uniform, scene_loss, zone_loss, foreground in events:
        if mode == "blackout" and uniform:
            continue
        if mode == "background" and (uniform or min(scene_loss, zone_loss) >= 0.95):
            continue
        if mode == "foreground" and (uniform or foreground >= 0.5):
            continue
        results.append((time, score))
    return results


def evaluate(label_data, before, after, tolerance, ablation=None):
    stats = []
    missing = []
    for name in sorted(label_data):
        recording = label_data[name]
        inputs = [directory / f"{name}.json" for directory in (before, after)]
        if not all(path.exists() for path in inputs):
            missing.append(name)
            continue
        base, candidate = [json.loads(path.read_text()) for path in inputs]
        report_path = after / "diagnostics" / inputs[1].name
        report = json.loads(report_path.read_text()) if report_path.exists() else None
        if ablation is not None and candidate.get("camera") is not None:
            if report is None:
                raise ValueError(f"Missing occlusion report for {name}")
            candidate["events"] = replay_filter(report["events"], ablation)
        kept = labels_for(recording, "kept")
        rejected = labels_for(recording, "rejected")
        base_times, times = (
            np.array([event[0] for event in result.get("events", [])], dtype=float)
            for result in (base, candidate)
        )
        old_kept = match(kept, base_times, tolerance)
        new_kept = match(kept, times, tolerance)
        old_rejected = match(rejected, np.delete(base_times, list(old_kept.values())), tolerance)
        new_rejected = match(rejected, np.delete(times, list(new_kept.values())), tolerance)
        stats.append({
            "video": name,
            "seconds": recording["duration"],
            "camera_before": base.get("camera"),
            "camera_after": candidate.get("camera"),
            "proposals_before": len(base_times),
            "proposals_after": len(times),
            "kept_labels": len(kept),
            "kept_matched_before": len(old_kept),
            "kept_matched_after": len(new_kept),
            "kept_lost": len(old_kept.keys() - new_kept.keys()),
            "kept_recovered": len(new_kept.keys() - old_kept.keys()),
            "rejected_labels": len(rejected),
            "rejected_matched_before": len(old_rejected),
            "rejected_matched_after": len(new_rejected),
            "unreviewed_before": len(base_times) - len(old_kept) - len(old_rejected),
            "unreviewed_after": len(times) - len(new_kept) - len(new_rejected),
        })
    totals = {
        field: sum(row[field] for row in stats)
        for field in stats[0] if field not in ("video", "camera_before", "camera_after")
    } if stats else {}
    return {"recordings": stats, "missing_recordings": missing, "totals": totals}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("variant", type=Path)
    parser.add_argument("--tolerance", type=float, default=1.0, choices=(0.5, 1.0, 1.5, 2.0))
    parser.add_argument(
        "--ablation", choices=("no-filter", "blackout", "background", "foreground"),
        help="Replay diagnostic signals from the variant folder's diagnostics subdirectory",
    )
    args = parser.parse_args()
    labels = json.loads(args.labels.read_text())
    print(json.dumps(evaluate(labels, args.baseline, args.variant, args.tolerance, args.ablation), indent=2))


if __name__ == "__main__":
    main()
