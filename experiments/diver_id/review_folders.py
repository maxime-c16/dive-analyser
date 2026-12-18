"""Materialize local provisional groups without changing any source or app record."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil

from automatic_review import load_rows


def export_folders(snapshot, rows, clips, output, now):
    if snapshot['mode'] != 'shadow' or snapshot['version'] != 1:
        raise ValueError('Unexpected review format')
    if datetime.fromisoformat(snapshot['expires_at']) <= now:
        raise ValueError('Review expired')
    pending = {c.id: c for c in rows if c.status == 'pending' and not c.diver and not c.skipped}
    items = [(int(diver), item) for diver, group in snapshot['groups'].items() for item in group]
    items.extend((None, item) for item in snapshot['review'])
    if len({item['id'] for _, item in items}) != len(items):
        raise ValueError('A clip cannot be in two groups')
    output.mkdir(mode=0o700, exist_ok=False)
    counts = Counter()
    for diver, item in items:
        c = pending.get(item['id'])
        if not c or not c.version['etag'] or any(item.get(k) != v for k, v in c.version.items()):
            counts['stale'] += 1
            continue
        a, b = [round(c.version[key] * 1000) for key in ('start_s', 'end_s')]
        source = next((p for v in (3, 2) if
                       (p := clips / f'{c.id}-{a}-{b}-v{v}.mp4').is_file() and not p.is_symlink()), None)
        if source is None:
            counts['unavailable'] += 1
            continue
        folder = output / (f'provisional-{diver}' if diver else 'unresolved')
        folder.mkdir(mode=0o700, exist_ok=True)
        with source.open('rb') as src, (folder / f'{c.id}.mp4').open('xb') as dest:
            shutil.copyfileobj(src, dest)
        counts['grouped' if diver else 'unresolved'] += 1
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('snapshot', 'current', 'clips', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export_folders(json.loads(args.snapshot.read_text()), load_rows(args.current),
                                    args.clips, args.output, datetime.now(timezone.utc))))


if __name__ == '__main__':
    main()
