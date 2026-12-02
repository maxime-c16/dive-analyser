#!/usr/bin/env python
"""Render library tiles on another machine (e.g. a Mac) and publish them on the server.

The server tick renders at most a few tiles a minute; after a TRANSFORM_VERSION
bump the backlog is the whole library. This moves the CPU work off the server:

    # on the worker machine (repo checkout + backend venv with numpy, ffmpeg):
    PYTHONPATH=backend python backend/scripts/animated_tiles_remote.py worker \
        --ssh diveanalyzer-server --container dive-analyser-backend-1 --jobs 6

The worker drives the server subcommands below through
`ssh HOST docker exec -i CONTAINER python scripts/animated_tiles_remote.py ...`;
bytes travel as tar streams on stdin/stdout, so no host paths, ports or
credentials beyond the ssh alias are involved. Publication reuses
animated_visuals.publish (thumbnail lock, proxy revalidation), so the worker
and the server tick can run at the same time; a duplicate is skipped.

Server subcommands (inside the backend container):
    pending --low N          one id window of proxies still missing a current tile (JSON)
    fetch --ids 1,2,3        tar of those proxies (only ready proxies under the media root)
    publish                  read a tar of rendered tiles from stdin and register them
    retime-sessions          re-time existing session-video tiles to FRAME_MS (no re-extraction)
"""
import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MAX_FETCH = 32
MAX_PROXY_BYTES = 64 * 1024**2
MAX_MANIFEST_BYTES = 1024**2


# ---------------------------------------------------------------- server side

def _server():
    import app.models  # noqa: F401  (register every mapped table)
    from app.config import get_settings
    from app.database import SessionLocal
    return SessionLocal, Path(get_settings().media_cache_root).resolve()


def cmd_pending(args):
    from sqlalchemy import func, select
    from app.models.media import MediaCacheEntry
    from app.services.animated_visuals import SCAN_WINDOW, pending_proxies
    factory, _ = _server()
    with factory() as db:
        max_id = db.execute(select(func.max(MediaCacheEntry.id))).scalar() or 0
        rows = pending_proxies(db, SCAN_WINDOW, args.low, args.low + SCAN_WINDOW)
    json.dump({'rows': [{'id': r.id, 'checksum': r.checksum_sha256} for r in rows],
               'next_low': args.low + SCAN_WINDOW, 'max_id': max_id}, sys.stdout)


def cmd_fetch(args):
    from app.models.media import MediaCacheEntry
    factory, root = _server()
    ids = [int(i) for i in args.ids.split(',') if i][:MAX_FETCH]
    with factory() as db:
        rows = db.query(MediaCacheEntry).filter(MediaCacheEntry.id.in_(ids),
            MediaCacheEntry.status == 'ready',
            MediaCacheEntry.rendition.in_(('proxy_720p', 'proxy_360p'))).all()
        rows = [(r.id, r.storage_path, r.checksum_sha256) for r in rows]
    manifest = []
    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as tar:
        for proxy_id, storage_path, checksum in rows:
            path = Path(storage_path).resolve()
            try:
                path.relative_to(root)
            except ValueError:
                continue
            if not path.is_file() or path.stat().st_size > MAX_PROXY_BYTES:
                continue
            tar.add(path, arcname=f'proxies/{proxy_id}.mp4')
            manifest.append({'id': proxy_id, 'checksum': checksum})
        data = json.dumps(manifest).encode()
        info = tarfile.TarInfo('manifest.json')
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))


def cmd_publish(args):
    from types import SimpleNamespace
    from app.models.media import MediaCacheEntry
    from app.services import animated_visuals as av
    factory, root = _server()
    tiles, manifest = {}, []
    with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as tar:
        for member in tar:
            if not member.isfile():
                continue
            if member.name == 'manifest.json' and member.size <= MAX_MANIFEST_BYTES:
                manifest = json.loads(tar.extractfile(member).read())
            elif (member.name.startswith('tiles/') and member.name.endswith('.webp')
                  and member.size <= av.MAX_BYTES and len(tiles) < MAX_FETCH):
                tiles[member.name] = tar.extractfile(member).read()
    report = {'published': 0, 'skipped': 0, 'invalid': 0, 'deferred': False}
    with factory() as db:
        bind = db.get_bind()
        for item in manifest[:MAX_FETCH]:
            data = tiles.get(f"tiles/{int(item['id'])}.webp")
            if not data or data[:4] != b'RIFF' or data[8:12] != b'WEBP':
                report['invalid'] += 1
                continue
            row = db.get(MediaCacheEntry, int(item['id']))
            db.rollback()
            if row is None or row.checksum_sha256 != item['checksum'] or row.status != 'ready':
                report['skipped'] += 1  # proxy changed since it was fetched
                continue
            row = SimpleNamespace(id=row.id, photos_asset_id=row.photos_asset_id,
                storage_path=row.storage_path, checksum_sha256=row.checksum_sha256)
            try:
                result = av.store(data, root)
            except av.Deferred:
                report['deferred'] = True  # disk floor: stop, nothing half-published
                break
            report['published' if av.publish(bind, row, result) else 'skipped'] += 1
    json.dump(report, sys.stdout)


def cmd_retime_sessions(args):
    from PIL import Image
    from app.services.animated_visuals import FRAME_MS
    from app.services.session_images import publish_images, session_image_files
    _server()
    done = kept = 0
    for video_id, path in session_image_files():
        if path.name != 'animated.webp':
            continue
        with Image.open(path) as image:
            frames, durations = [], []
            for index in range(getattr(image, 'n_frames', 1)):
                image.seek(index)
                image.load()
                durations.append(image.info.get('duration'))
                frames.append(image.convert('RGB'))
        if len(frames) < 2 or set(durations) == {FRAME_MS}:
            kept += 1
            continue
        staging = path.parent / f'animated.{os.getpid()}.tmp'
        try:
            frames[0].save(staging, format='WEBP', quality=78, save_all=True,
                           append_images=frames[1:], duration=FRAME_MS, loop=0)
            publish_images(path.parent, {'animated': staging})
            done += 1
        finally:
            staging.unlink(missing_ok=True)
    json.dump({'retimed': done, 'unchanged': kept}, sys.stdout)


# ---------------------------------------------------------------- worker side

def _remote(args, *command, stdin=None):
    return subprocess.run(['ssh', args.ssh, 'docker', 'exec', '-i', args.container, 'python',
                           'scripts/animated_tiles_remote.py', *command],
                          input=stdin, capture_output=True, check=True, timeout=600).stdout


def _render(path):
    """Same rendering as the server tick (animated_visuals.sequence), tagged by style."""
    from app.services import animated_visuals as av
    from app.services import chrono_tiles
    with tempfile.TemporaryDirectory() as temp:
        try:
            frames, kind = chrono_tiles.render(Path(path), None,
                lambda a, cap, **kw: av._run_bounded(a, None, cap, **kw)), 'chrono'
        except chrono_tiles.Unfit:
            frames, kind = [(f, av.FRAME_MS) for f in av._frames(Path(path), temp, None)], 'stills'
        return av.encode(frames), kind


def _render_safe(path):
    try:
        return _render(path)
    except Exception as exc:  # noqa: BLE001 - one bad proxy must not stop the batch
        return None, type(exc).__name__


def cmd_worker(args):
    os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')  # no DB on the worker
    low, failed, totals = args.low, set(), {'published': 0, 'skipped': 0, 'chrono': 0, 'stills': 0, 'errors': 0}
    started = time.monotonic()
    with ProcessPoolExecutor(args.jobs) as pool:
        while True:
            window = json.loads(_remote(args, 'pending', '--low', str(low)))
            ids = [r['id'] for r in window['rows'] if r['id'] not in failed]
            for i in range(0, len(ids), args.batch):
                chunk = ids[i:i + args.batch]
                with tempfile.TemporaryDirectory() as temp:
                    with tarfile.open(fileobj=io.BytesIO(_remote(args, 'fetch', '--ids', ','.join(map(str, chunk))))) as tar:
                        tar.extractall(temp, filter='data')
                    manifest = json.loads(Path(temp, 'manifest.json').read_text())
                    paths = [str(Path(temp, 'proxies', f"{m['id']}.mp4")) for m in manifest]
                    rendered = list(pool.map(_render_safe, paths))
                    out, published = io.BytesIO(), []
                    with tarfile.open(fileobj=out, mode='w') as tar:
                        for item, (data, kind) in zip(manifest, rendered):
                            if data is None:
                                failed.add(item['id'])
                                totals['errors'] += 1
                                continue
                            totals[kind] += 1
                            info = tarfile.TarInfo(f"tiles/{item['id']}.webp")
                            info.size = len(data)
                            tar.addfile(info, io.BytesIO(data))
                            published.append(item)
                        data = json.dumps(published).encode()
                        info = tarfile.TarInfo('manifest.json')
                        info.size = len(data)
                        tar.addfile(info, io.BytesIO(data))
                    report = json.loads(_remote(args, 'publish', stdin=out.getvalue()))
                    totals['published'] += report['published']
                    totals['skipped'] += report['skipped'] + report['invalid']
                    if report['deferred']:
                        print('server disk floor reached: stopping', file=sys.stderr)
                        return 1
                print(json.dumps({'window': low, **totals,
                                  'elapsed_s': round(time.monotonic() - started)}), flush=True)
            if window['next_low'] >= window['max_id']:
                break
            low = window['next_low']
    print(json.dumps({'done': True, **totals}), flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('pending')
    p.add_argument('--low', type=int, default=0)
    p = sub.add_parser('fetch')
    p.add_argument('--ids', required=True)
    sub.add_parser('publish')
    sub.add_parser('retime-sessions')
    p = sub.add_parser('worker')
    p.add_argument('--ssh', default='diveanalyzer-server')
    p.add_argument('--container', default='dive-analyser-backend-1')
    p.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) - 2))
    p.add_argument('--batch', type=int, default=16)
    p.add_argument('--low', type=int, default=0, help='first id window (resume)')
    args = parser.parse_args(argv)
    if args.cmd == 'worker' and not 1 <= args.batch <= MAX_FETCH:
        parser.error(f'--batch must be 1..{MAX_FETCH}')
    handler = {'pending': cmd_pending, 'fetch': cmd_fetch, 'publish': cmd_publish,
               'retime-sessions': cmd_retime_sessions, 'worker': cmd_worker}[args.cmd]
    return handler(args) or 0


if __name__ == '__main__':
    sys.exit(main())
