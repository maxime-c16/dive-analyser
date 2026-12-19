"""Save my dives to Photos: own new clips only, offered once, Shortcut link scoped."""
from datetime import datetime, timedelta
from urllib.parse import urlparse

from app.config import get_settings
from app.models.dive import Dive
from app.models.photos_autosave import PhotosAutosaveSettings
from tests.test_member_dive_visibility import workspace


def _enable_with_backlog(db, login, name, users):
    client = login(name)
    assert client.put('/api/v1/photos-autosave', json={'enabled': True}).json()['enabled'] is True
    # The fixture's clips predate the setting: move its start back to include them.
    db.get(PhotosAutosaveSettings, users[name].id).since = datetime(2000, 1, 1)
    db.commit()
    return client


def test_off_by_default_and_only_clips_after_turning_it_on(workspace):
    db, login, dives, users, _ = workspace
    client = login('alice')
    state = client.get('/api/v1/photos-autosave').json()
    assert state['available'] is True and state['enabled'] is False and state['pending'] == 0
    assert client.get('/api/v1/photos-autosave/pending').json() == {'pending': 0, 'clips': []}
    state = client.put('/api/v1/photos-autosave', json={'enabled': True}).json()
    # Existing clips are not dumped into Photos.
    assert state['enabled'] is True and state['pending'] == 0
    dive = db.get(Dive, dives['alice-public'])
    dive.created_at = datetime.utcnow() + timedelta(seconds=5)
    db.commit()
    clips = client.get('/api/v1/photos-autosave/pending').json()['clips']
    assert [clip['id'] for clip in clips] == [dives['alice-public']]
    assert clips[0]['url'] == f"/api/v1/dives/{dives['alice-public']}/download"


def test_own_clips_only_offered_once_and_pending_deposits_wait(workspace):
    db, login, dives, users, _ = workspace
    client = _enable_with_backlog(db, login, 'alice', users)
    pending = client.get('/api/v1/photos-autosave/pending').json()
    assert {clip['id'] for clip in pending['clips']} == {dives['alice-public'], dives['alice-private']}
    deposit = db.get(Dive, dives['alice-private'])
    deposit.batch_id, deposit.accepted_at = 'batch-1', None
    db.commit()
    assert client.get('/api/v1/photos-autosave/pending').json()['pending'] == 1
    # Someone else's clip cannot be reported, the own one is recorded once.
    result = client.post('/api/v1/photos-autosave/saved', json={'dive_ids': [dives['alice-public'], dives['bob-public']]}).json()
    assert result['saved'] == 1 and result['pending'] == 0
    assert client.post('/api/v1/photos-autosave/saved', json={'dive_ids': [dives['alice-public']]}).json()['saved'] == 0
    # Accepting the deposit makes it Alice's clip.
    db.get(Dive, dives['alice-private']).accepted_at = datetime.utcnow()
    db.commit()
    assert [c['id'] for c in client.get('/api/v1/photos-autosave/pending').json()['clips']] == [dives['alice-private']]
    # Bob sees none of this.
    assert login('bob').get('/api/v1/photos-autosave').json()['pending'] == 0


def test_mutations_refuse_other_origins(workspace):
    _, login, _, _, _ = workspace
    client = login('alice')
    response = client.put('/api/v1/photos-autosave', json={'enabled': True}, headers={'Origin': 'https://evil.test'})
    assert response.status_code == 403
    assert client.post('/api/v1/photos-autosave/shortcut-link', headers={'Origin': 'https://evil.test'}).status_code == 403


def test_shortcut_link_reads_and_acknowledges_own_pending_clips(workspace, monkeypatch):
    db, login, dives, users, _ = workspace
    monkeypatch.setattr(get_settings(), 'media_xaccel_enabled', False)
    monkeypatch.setattr(get_settings(), 'app_public_url', 'https://dives.example.test/')
    client = _enable_with_backlog(db, login, 'alice', users)
    link = client.post('/api/v1/photos-autosave/shortcut-link').json()
    assert link['shortcut']['linked'] is True
    assert link['url'].startswith('https://dives.example.test/api/v1/photos-autosave/shortcut/dph_')
    feed_path = urlparse(link['url']).path
    client.cookies.clear()
    feed = client.get(feed_path)
    assert feed.status_code == 200 and feed.headers['cache-control'] == 'private, no-store'
    clips = feed.json()['clips']
    assert {clip['id'] for clip in clips} == {dives['alice-public'], dives['alice-private']}
    first = clips[0]
    assert first['url'].startswith('https://dives.example.test/')
    video = client.get(urlparse(first['url']).path)
    assert video.status_code == 200 and video.content == b'cached test video'
    assert video.headers['content-disposition'].startswith('attachment; filename="dive-')
    # The link never reaches another diver's clip, even a public one.
    other = urlparse(first['url']).path.rsplit('/', 1)[0] + f"/{dives['bob-public']}"
    assert client.get(other).status_code == 404
    assert client.post(other + '/saved').json() == {'saved': 0}
    # The link is not a session: the member's other routes stay closed.
    assert client.get('/api/v1/photos-autosave').status_code == 401
    assert client.post(urlparse(first['done_url']).path).json() == {'saved': 1}
    assert [c['id'] for c in client.get(feed_path).json()['clips']] == [clips[1]['id']]
    # A saved clip is no longer served through the link.
    assert client.get(urlparse(first['url']).path).status_code == 404
    assert db.get(PhotosAutosaveSettings, users['alice'].id).token_last_used_at is not None


def test_shortcut_link_stops_when_replaced_removed_or_turned_off(workspace):
    db, login, _, users, _ = workspace
    client = _enable_with_backlog(db, login, 'alice', users)
    old = urlparse(client.post('/api/v1/photos-autosave/shortcut-link').json()['url']).path
    new = urlparse(client.post('/api/v1/photos-autosave/shortcut-link').json()['url']).path
    assert client.get(old).status_code == 404
    assert len(client.get(new).json()['clips']) == 2
    client.put('/api/v1/photos-autosave', json={'enabled': False})
    assert client.get(new).json() == {'clips': []}
    assert client.delete('/api/v1/photos-autosave/shortcut-link').json()['shortcut']['linked'] is False
    assert client.get(new).status_code == 404
    assert client.get('/api/v1/photos-autosave/shortcut/not-a-token').status_code == 404
    client.put('/api/v1/photos-autosave', json={'enabled': True})
    last = urlparse(client.post('/api/v1/photos-autosave/shortcut-link').json()['url']).path
    assert client.get(last).status_code == 200
    account = db.get(type(users['alice']), users['alice'].id)
    account.is_active = False
    db.commit()
    assert client.get(last).status_code == 404


def test_shortcut_feed_skips_clips_without_a_ready_video(workspace, monkeypatch):
    db, login, dives, users, _ = workspace
    from app.api.v1 import photos_autosave as api
    client = _enable_with_backlog(db, login, 'alice', users)
    path = urlparse(client.post('/api/v1/photos-autosave/shortcut-link').json()['url']).path
    ready = {dives['alice-public']}
    monkeypatch.setattr(api, '_downloadable', lambda _db, _user, dive_id: dive_id in ready)
    assert [c['id'] for c in client.get(path).json()['clips']] == [dives['alice-public']]


def test_unmigrated_database_reads_as_unavailable(workspace, monkeypatch):
    _, login, _, _, _ = workspace
    from app.services import photos_autosave
    monkeypatch.setattr(photos_autosave, 'schema_ready', lambda db: False)
    client = login('alice')
    assert client.get('/api/v1/photos-autosave').json()['available'] is False
    assert client.put('/api/v1/photos-autosave', json={'enabled': True}).status_code == 404
    client.cookies.clear()
    assert client.get('/api/v1/photos-autosave/shortcut/dph_whatever').status_code == 404
