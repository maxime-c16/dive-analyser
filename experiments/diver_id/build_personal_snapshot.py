"""Build the private, expiring shortlist read by the second triage tab."""

import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile

from self_evaluate import (
    clip_vector, estimate, evaluate_questions, normalize_per_recording, threshold_from_other_sessions,
)

MAX_SUGGESTIONS = 200


def read_rows(path):
    with path.open(newline="") as stream:
        return {int(row["id"]): row for row in csv.DictReader(stream)}


def read_features(full_frame, zoomed):
    def parse(path):
        with path.open() as stream:
            return dict(json.loads(line) for line in stream)

    full, zoom = parse(full_frame), parse(zoomed)
    selected = {}
    for clip in full.keys() | zoom.keys():
        original = full.get(clip, {}).get("person")
        crop = zoom.get(clip, {}).get("person")
        person = crop if crop and (not original or crop["geometry"][-1] > original["geometry"][-1]) else original
        if person:
            selected[clip] = {"person": person}
    return selected


def make_vectors(rows, features):
    raw = {clip: v for clip in rows if (v := clip_vector(features, clip, "palette", "person")) is not None}
    return normalize_per_recording(rows, raw)


def write_snapshot(path, snapshot):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as staging:
        staging_path = Path(staging.name)
        try:
            json.dump(snapshot, staging, separators=(",", ":"), allow_nan=False)
            staging.flush()
            staging_path.replace(path)
        finally:
            staging_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", required=True, type=Path)
    parser.add_argument("--queue", required=True, type=Path)
    parser.add_argument("--history-features", required=True, nargs=2, type=Path, metavar=("FULL", "ZOOM"))
    parser.add_argument("--queue-features", required=True, nargs=2, type=Path, metavar=("FULL", "ZOOM"))
    parser.add_argument("--owner-user-id", required=True, type=int)
    parser.add_argument("--diver-id", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.owner_user_id < 1 or args.diver_id < 1:
        parser.error("The profile must name a valid account and diver")

    history, queue = read_rows(args.history), read_rows(args.queue)
    history_features = read_features(*args.history_features)
    queue_features = read_features(*args.queue_features)
    history_vectors = make_vectors(history, history_features)
    queue_vectors = make_vectors(queue, queue_features)
    labels = {clip: int(int(row["diver"]) == args.diver_id) for clip, row in history.items()}
    if not history_vectors or len({history[c]["session"] for c in history_vectors}) < 3:
        parser.error("Need tracked examples from at least three historical sessions")
    if history.keys() & queue.keys():
        parser.error("History and queue must be disjoint")
    # Score the queue only with a cutoff measured on other sessions.
    out_of_session, _ = evaluate_questions(history, labels, history_vectors, earlier_only=False)
    cutoff = threshold_from_other_sessions(labels, out_of_session)
    if cutoff > 1:
        parser.error("The historical predictions did not establish the pilot cutoff")
    scores = estimate(labels, history_vectors | queue_vectors, history, queue)
    suggestions = []
    for clip in sorted(scores, key=lambda clip: (-scores[clip], clip)):
        row = queue[clip]
        if scores[clip] < cutoff or not row["etag"]:
            continue
        suggestions.append({
            "id": clip,
            "video_id": int(row["video"]),
            "revision": int(row["cut_revision"]),
            "etag": row["etag"],
            "start_s": float(row["t"]),
            "end_s": float(row["end_s"]),
            "detection_s": round(float(row["hit"]), 3),
        })
        if len(suggestions) == MAX_SUGGESTIONS:
            break

    write_snapshot(args.output, {
        "owner_user_id": args.owner_user_id,
        "diver_id": args.diver_id,
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
        "items": suggestions,
    })
    print(f"{len(history_vectors)} historical tracks, {len(scores)} queue clips scored, "
          f"{len(suggestions)} suggestions at cutoff {cutoff:.3f}")


if __name__ == "__main__":
    main()
