"""Feed sanitized, hidden-label replay to the actual UI solver via Node 24+."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import random
import subprocess

from replay import load_clips


def synthetic(seed):
    # Irregular cadence, dropped turns, swaps and departures. No visual features.
    rng = random.Random(seed)
    rows = []
    for session in range(10):
        divers = list(range(1, 6 + session % 4))
        time = 0
        for lap in range(16):
            if lap == 11:
                divers.pop()
            if rng.random() < .4:
                i = rng.randrange(len(divers) - 1)
                divers[i:i+2] = reversed(divers[i:i+2])
            for diver in divers:
                if rng.random() < .09:
                    continue
                time += rng.uniform(12, 27)
                rows.append(dict(key=str(session), id=len(rows)+1, t=time, diver=diver, video=session))
    return rows


def sessions(rows, features):
    groups = defaultdict(list)
    for row in rows:
        track = features.get(row['id'], {}).get('person') or {}
        # The last 108 coordinates are square-root HSV histogram bins.
        palette = (track.get('palette') or [])[15:]
        groups[row['key']].append(dict(
            id=row['id'], t=row['t'], diver=row['diver'], video=row['video'],
            palette=palette if len(palette) == 108 else [],
        ))
    return [sorted(group, key=lambda x: (x['t'], x['id'])) for group in groups.values()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--labels', type=Path, help='Private export.sql CSV')
    source.add_argument('--synthetic', action='store_true')
    parser.add_argument('--seed', type=int, default=72)
    parser.add_argument('--batches', type=int, default=1, help='Ten sessions per consecutive seed')
    parser.add_argument('--features', type=Path, help='Optional self_replay.py features JSONL')
    args = parser.parse_args()
    if args.synthetic and args.features:
        parser.error('Synthetic replay does not take personal features')
    if args.batches < 1 or (not args.synthetic and args.batches != 1):
        parser.error('Multiple batches apply only to synthetic replay')
    rows = [] if args.synthetic else load_clips(args.labels)
    if not args.synthetic and not rows:
        parser.error('No eligible clips')
    features = {}
    if args.features:
        with args.features.open() as stream:
            features = dict(json.loads(line) for line in stream)
    groups = sessions(rows, features)
    if args.synthetic:
        for seed in range(args.seed, args.seed + args.batches):
            groups.extend(sessions(synthetic(seed), {}))
    data = dict(synthetic=args.synthetic, sessions=groups, visual=bool(features))
    subprocess.run(['node', str(Path(__file__).with_suffix('.mjs'))],
                   input=json.dumps(data, allow_nan=False), text=True, check=True)


if __name__ == '__main__':
    main()
