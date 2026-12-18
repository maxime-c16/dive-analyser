"""Run the Mac worker's diver-identity path over the private source windows.

Uses ``mac-agent/src/diver_identity.py`` as the worker does (ONNX person
detector, ONNX CLIP-ReID; with ``--online`` the fall offset is learned per
recording from its earlier clips, otherwise the constant) on ``src/<id>.mp4``
windows that end 2.5 s after the detector time, and writes, for
``takeoff_review_sim.py``:

* ``<out>/crops.npz``: one row per crop (``ids``, ``k``, ``x``, ``q``), all clips
  with at least one crop, as the experiment's archives;
* ``<out>/clips.npz``: one row per clip with the pooled vector the worker
  uploads (only clips with three crops or more);
* ``<out>/index-<shard>.jsonl``: ``id``, ``n``, ``loose_scale``, ``ambiguous``,
  ``subject_conf``, ``why``, ``extract_s``, ``embed_s``.

Resumable; shard with ``--shard i/n`` and ``--merge`` at the end. Aggregate
counts only on stdout.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mac-agent"))
from src import diver_identity as di


def run(args) -> None:
    part, parts = map(int, args.shard.split("/"))
    models = di.Models(args.models, threads=args.threads, coreml=not args.cpu)
    decoder = di.Decoder()
    offsets = json.loads(args.offsets.read_text()) if args.offsets else None
    with args.rows.open(newline="") as source:
        rows = [r for r in csv.DictReader(source) if (args.windows / f"{r['id']}.mp4").exists()]
    index = args.output / f"index-{part}.jsonl"
    vectors = args.output / f"vectors-{part}"
    vectors.mkdir(exist_ok=True)
    seen = [json.loads(line) for line in index.open()] if index.exists() else []
    done = {item["id"] for item in seen}
    ends: dict[str, list] = {}
    if args.online:
        # Whole recordings per shard, each in recording order, as the worker learns its offset clip by clip.
        videos = sorted({r["video"] for r in rows}, key=lambda v: -sum(r["video"] == v for r in rows))
        mine = set(videos[part::parts])
        rows = sorted((r for r in rows if r["video"] in mine), key=lambda r: (int(r["video"]), r["recorded_at"], float(r["t"])))
        video_of = {int(r["id"]): r["video"] for r in rows}
        for item in seen:
            ends.setdefault(video_of[item["id"]], []).append(item.get("fall_end"))
        rows = [r for r in rows if int(r["id"]) not in done]
    else:
        rows = [r for r in rows if int(r["id"]) % parts == part and int(r["id"]) not in done]
    if args.limit:
        rows = rows[:args.limit]
    with index.open("a") as out:
        for row in rows:
            clip = int(row["id"])
            window = args.windows / f"{clip}.mp4"
            offset = di.FALL_OFFSET_S if offsets is None else offsets.get(row["video"], di.FALL_OFFSET_S)
            t0 = time.perf_counter()
            fall_end = None
            try:
                if args.online:
                    fall_end = di.survey_end(window, decoder)
                    offset = di.recording_offset(ends.get(row["video"], []))
                    ends.setdefault(row["video"], []).append(fall_end)
                found = di.extract(window, models.detector, decoder, offset=offset)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError, cv2.error):
                found = di._empty("unreadable")
            t1 = time.perf_counter()
            if args.jpeg:  # the experiment embedded crops written as JPEG (quality 96)
                found["crops"] = [cv2.imdecode(cv2.imencode(".jpg", c, [cv2.IMWRITE_JPEG_QUALITY, 96])[1], cv2.IMREAD_COLOR)
                                  for c in found["crops"]]
            x = models.embedder.embed(found["crops"]) if found["crops"] else np.empty((0, di.VECTOR_DIM), np.float32)
            t2 = time.perf_counter()
            if len(x):
                np.save(vectors / f"{clip}.npy", x)
            item = {"id": clip, "n": found["n"], "loose_scale": found["loose_scale"], "ambiguous": found["ambiguous"],
                    "subject_conf": found["subject_conf"], "extract_s": round(t1 - t0, 2), "embed_s": round(t2 - t1, 2),
                    "offset": offset, "fall_end": fall_end,
                    **({"why": found["why"]} if "why" in found else {})}
            print(json.dumps(item), file=out, flush=True)


def merge(args) -> None:
    items = [json.loads(line) for p in sorted(args.output.glob("index-*.jsonl")) for line in p.open()]
    ids, ks, xs, clip_ids, clip_x = [], [], [], [], []
    for item in sorted(items, key=lambda i: i["id"]):
        path = next(args.output.glob(f"vectors-*/{item['id']}.npy"), None)
        if path is None:
            continue
        x = np.load(path)
        ids += [item["id"]] * len(x)
        ks += list(range(len(x)))
        xs.append(x)
        if len(x) >= di.MIN_CROPS:
            clip_ids.append(item["id"])
            clip_x.append(di.pooled(x))
    x = np.concatenate(xs).astype(np.float32)
    np.savez(args.output / "crops.npz", ids=np.array(ids, np.int64), k=np.array(ks, np.int64), x=x,
             q=np.ones(len(ids), np.float32))
    np.savez(args.output / "clips.npz", ids=np.array(clip_ids, np.int64), k=np.zeros(len(clip_ids), np.int64),
             x=np.stack(clip_x).astype(np.float32), q=np.ones(len(clip_ids), np.float32))
    for name in ("crops", "clips"):
        folds = args.output / f"{name}.folds"
        folds.mkdir(exist_ok=True)
        for date in args.fold_dates:
            link = folds / f"{date}.npz"
            if not link.exists():
                link.symlink_to(args.output / f"{name}.npz")
    with (args.output / "index.jsonl").open("w") as out:
        for item in items:
            print(json.dumps(item), file=out)
    ext = np.array([i["extract_s"] for i in items])
    emb = np.array([i["embed_s"] for i in items if i["n"]])
    print(json.dumps({"clips": len(items), "with_crops": len(set(ids)), "with_3": len(clip_ids),
                      "extract_s_median": round(float(np.median(ext)), 2), "extract_s_p90": round(float(np.percentile(ext, 90)), 2),
                      "embed_s_median": round(float(np.median(emb)), 2) if len(emb) else None}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--windows", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--shard", default="0/1")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--offsets", type=Path, help="per-recording fall offsets (experiment survey) instead of the constant")
    parser.add_argument("--online", action="store_true",
                        help="learn each recording's offset from its earlier clips, as the worker does")
    parser.add_argument("--jpeg", action="store_true", help="JPEG round trip of the crops before embedding (diagnostic)")
    parser.add_argument("--merge", action="store_true")
    parser.add_argument("--fold-dates", nargs="*", default=[])
    args = parser.parse_args()
    os.umask(0o077)
    cv2.setNumThreads(args.threads)
    args.output.mkdir(parents=True, exist_ok=True)
    merge(args) if args.merge else run(args)


if __name__ == "__main__":
    main()
