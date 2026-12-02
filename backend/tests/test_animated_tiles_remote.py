"""Off-server tile rendering: pending -> fetch -> render -> publish over tar streams."""
import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models.media import MediaCacheEntry
from app.models.photos_asset import PhotosAsset
from app.services import animated_visuals as av
from tests.test_chrono_tiles import _dive

pytestmark = pytest.mark.skipif(not shutil.which('ffmpeg'), reason='ffmpeg required')

spec = importlib.util.spec_from_file_location(
    'animated_tiles_remote', Path(__file__).resolve().parents[1] / 'scripts' / 'animated_tiles_remote.py')
remote = importlib.util.module_from_spec(spec)
spec.loader.exec_module(remote)


class Pipe(io.BytesIO):
    """Stands in for sys.stdin/sys.stdout: text writes and a binary .buffer."""
    @property
    def buffer(self):
        return self

    def write(self, data):
        return super().write(data.encode() if isinstance(data, str) else data)


@pytest.fixture
def server(test_db, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), 'media_cache_root', str(tmp_path))
    monkeypatch.setattr(av.shutil, 'disk_usage', lambda _: SimpleNamespace(free=100 * 1024**3))
    factory = sessionmaker(bind=test_db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(remote, '_server', lambda: (factory, tmp_path.resolve()))
    return tmp_path


def call(monkeypatch, handler, stdin=b'', **args):
    out = Pipe()
    monkeypatch.setattr(sys, 'stdout', out)
    monkeypatch.setattr(sys, 'stdin', Pipe(stdin))
    handler(SimpleNamespace(**args))
    return out.getvalue()


def _proxy(db, root):
    path = _dive(root)
    asset = PhotosAsset(video_uuid='remote-dive')
    db.add(asset)
    db.flush()
    entry = MediaCacheEntry(photos_asset_id=asset.id, media_key='remote-proxy', rendition='proxy_720p',
        storage_path=str(path.resolve()), size_bytes=path.stat().st_size,
        checksum_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), status='ready')
    db.add(entry)
    db.commit()
    return entry


def _tiles(manifest, tiles):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w') as tar:
        for name, data in [*tiles.items(), ('manifest.json', json.dumps(manifest).encode())]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def test_worker_round_trip_publishes_once_and_revalidates(test_db, server, monkeypatch, tmp_path):
    proxy = _proxy(test_db, server)
    pending = json.loads(call(monkeypatch, remote.cmd_pending, low=0))
    assert [r['id'] for r in pending['rows']] == [proxy.id]

    fetched = call(monkeypatch, remote.cmd_fetch, ids=f'{proxy.id},999')
    work = tmp_path / 'worker'
    with tarfile.open(fileobj=io.BytesIO(fetched)) as tar:
        tar.extractall(work, filter='data')
    manifest = json.loads((work / 'manifest.json').read_text())
    assert manifest == [{'id': proxy.id, 'checksum': proxy.checksum_sha256}]

    data, kind = remote._render(str(work / 'proxies' / f'{proxy.id}.mp4'))
    assert kind == 'chrono' and len(data) <= av.MAX_BYTES
    payload = _tiles(manifest, {f'tiles/{proxy.id}.webp': data})

    report = json.loads(call(monkeypatch, remote.cmd_publish, stdin=payload))
    assert report == {'published': 1, 'skipped': 0, 'invalid': 0, 'deferred': False}
    tile = test_db.query(MediaCacheEntry).filter_by(rendition='animated').one()
    assert tile.transform_version == av.TRANSFORM_VERSION
    assert Path(tile.storage_path).read_bytes() == data
    assert json.loads(call(monkeypatch, remote.cmd_pending, low=0))['rows'] == []
    # Re-publishing (worker retry, or the server tick won the race) is a no-op.
    assert json.loads(call(monkeypatch, remote.cmd_publish, stdin=payload))['skipped'] == 1
    assert test_db.query(MediaCacheEntry).filter_by(rendition='animated').count() == 1


def test_publish_rejects_changed_proxies_and_non_webp(test_db, server, monkeypatch):
    proxy = _proxy(test_db, server)
    stale = _tiles([{'id': proxy.id, 'checksum': 'f' * 64}], {f'tiles/{proxy.id}.webp': b'RIFF\0\0\0\0WEBPVP8 '})
    assert json.loads(call(monkeypatch, remote.cmd_publish, stdin=stale))['skipped'] == 1
    bogus = _tiles([{'id': proxy.id, 'checksum': proxy.checksum_sha256}], {f'tiles/{proxy.id}.webp': b'<html>'})
    assert json.loads(call(monkeypatch, remote.cmd_publish, stdin=bogus))['invalid'] == 1
    assert test_db.query(MediaCacheEntry).filter_by(rendition='animated').count() == 0


def test_fetch_refuses_paths_outside_the_media_root(test_db, server, monkeypatch, tmp_path_factory):
    proxy = _proxy(test_db, server)
    outside = tmp_path_factory.mktemp('outside') / 'x.mp4'
    outside.write_bytes(b'not media')
    proxy.storage_path = str(outside)
    test_db.commit()
    with tarfile.open(fileobj=io.BytesIO(call(monkeypatch, remote.cmd_fetch, ids=str(proxy.id)))) as tar:
        assert tar.getnames() == ['manifest.json']


def test_retime_sessions_slows_existing_tiles_without_reextracting(server, monkeypatch):
    from PIL import Image
    from app.services.session_images import image_path
    path = image_path(7, 'animated')
    path.parent.mkdir(parents=True)
    frames = [Image.new('RGB', (36, 64), (i * 20, 0, 0)) for i in range(10)]
    frames[0].save(path, format='WEBP', save_all=True, append_images=frames[1:], duration=220, loop=0)
    assert json.loads(call(monkeypatch, remote.cmd_retime_sessions)) == {'retimed': 1, 'unchanged': 0}
    with Image.open(path) as image:
        assert image.n_frames == 10
        for i in range(image.n_frames):
            image.seek(i)
            image.load()
            assert image.info['duration'] == av.FRAME_MS
    assert not list(path.parent.glob('*.tmp'))
    assert json.loads(call(monkeypatch, remote.cmd_retime_sessions)) == {'retimed': 0, 'unchanged': 1}
