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


def test_on_by_default_and_turning_it_back_on_starts_from_then(workspace):
    db, login, dives, users, _ = workspace
    client = login('alice')
    # No row yet: on, from the account's creation (the fixture's clips came after).
    state = client.get('/api/v1/photos-autosave').json()
    assert state['available'] is True and state['enabled'] is True and state['pending'] == 2
    assert client.put('/api/v1/photos-autosave', json={'enabled': False}).json() == {
        **state, 'enabled': False, 'pending': 0}
    assert client.get('/api/v1/photos-autosave/pending').json() == {'pending': 0, 'clips': []}
    state = client.put('/api/v1/photos-autosave', json={'enabled': True}).json()
    # Turning it back on does not dump what arrived before into Photos.
    assert state['enabled'] is True and state['pending'] == 0
    dive = db.get(Dive, dives['alice-public'])
    dive.created_at = datetime.utcnow() + timedelta(seconds=5)
    db.commit()
    clips = client.get('/api/v1/photos-autosave/pending').json()['clips']
    assert [clip['id'] for clip in clips] == [dives['alice-public']]
    assert clips[0]['url'] == f"/api/v1/dives/{dives['alice-public']}/download"


def test_accounts_without_a_row_never_start_before_the_launch(workspace):
    db, login, _, users, _ = workspace
    # The migration's backfill (since = launch) missed bob: he still starts at the launch, not at his creation.
    db.add(PhotosAutosaveSettings(user_id=users['alice'].id, enabled=True, since=datetime.utcnow() + timedelta(seconds=5)))
    db.commit()
    state = login('bob').get('/api/v1/photos-autosave').json()
    assert state['enabled'] is True and state['pending'] == 0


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
    # Bob only ever gets his own clips.
    bob = login('bob').get('/api/v1/photos-autosave/pending').json()['clips']
    assert {clip['id'] for clip in bob} == {dives['bob-public'], dives['bob-private']}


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
    # Reading the feed is not a save: the app keeps offering the clips.
    db.expire_all()
    assert db.get(PhotosAutosaveSettings, users['alice'].id).token_last_used_at is None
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
    db.expire_all()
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


def test_clips_without_a_ready_video_do_not_block_the_others(workspace, monkeypatch):
    db, login, dives, users, _ = workspace
    monkeypatch.setattr(get_settings(), 'media_xaccel_enabled', False)
    client = _enable_with_backlog(db, login, 'alice', users)
    path = urlparse(client.post('/api/v1/photos-autosave/shortcut-link').json()['url']).path
    db.get(Dive, dives['alice-private']).video_uuid = 'f' * 32  # no file anywhere yet
    db.commit()
    assert [c['id'] for c in client.get(path).json()['clips']] == [dives['alice-public']]
    listed = client.get('/api/v1/photos-autosave/pending', params={'limit': 1}).json()
    assert listed['pending'] == 2 and [c['id'] for c in listed['clips']] == [dives['alice-public']]


def test_shortcut_links_stay_out_of_the_access_log():
    import logging
    from app.services.photos_autosave import RedactShortcutLinks
    record = logging.LogRecord('uvicorn.access', logging.INFO, '', 0, '%s - "%s %s HTTP/%s" %d', (
        '10.0.0.1', 'GET', '/api/v1/photos-autosave/shortcut/dph_s3cret-Token_x/clips/7?quality=original', '1.1', 302,
    ), None)
    assert RedactShortcutLinks().filter(record) is True
    assert 's3cret' not in record.getMessage()
    assert '/shortcut/dph_[redacted]/clips/7?quality=original' in record.getMessage()


def test_slow_requests_log_the_link_redacted(workspace, monkeypatch):
    import logging
    from app import main
    db, login, _, users, _ = workspace
    path = urlparse(_enable_with_backlog(db, login, 'alice', users).post('/api/v1/photos-autosave/shortcut-link').json()['url']).path
    monkeypatch.setattr(main.settings, 'slow_request_log_ms', 0)
    seen = []
    handler = logging.Handler()
    handler.emit = lambda record: seen.append(record.getMessage())
    logger = logging.getLogger('app.main')
    monkeypatch.setattr(logger, 'disabled', False)
    monkeypatch.setattr(logger, 'level', logging.WARNING)
    previous = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    logger.addHandler(handler)
    try:
        login('bob').get(path)
    finally:
        logger.removeHandler(handler)
        logging.disable(previous)
    logged = [m for m in seen if '/shortcut/' in m]
    assert logged and all('/shortcut/dph_[redacted]' in m and path not in m for m in logged)


def test_unmigrated_database_reads_as_unavailable(workspace, monkeypatch):
    _, login, _, _, _ = workspace
    from app.services import photos_autosave
    monkeypatch.setattr(photos_autosave, 'schema_ready', lambda db: False)
    client = login('alice')
    assert client.get('/api/v1/photos-autosave').json()['available'] is False
    assert client.put('/api/v1/photos-autosave', json={'enabled': True}).status_code == 404
    client.cookies.clear()
    assert client.get('/api/v1/photos-autosave/shortcut/dph_whatever').status_code == 404
