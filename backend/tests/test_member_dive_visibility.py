"""Real multi-account API tests for ownership, privacy, media and caches."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.database import Base, get_db
from app.main import app
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.photos_asset import PhotosAsset
from app.models.media import MediaCacheEntry
from app.models.media_backbone import MediaRevision
from app.services.user_access import can_user_access_cache_entry, can_user_access_media
from app.models.session import Session as TrainingSession
from app.models.user_auth import AppUser, UserDiverAccess
from app.services.sessions import create_session
from app.services.user_access import can_user_access_video


@pytest.fixture()
def workspace(tmp_path):
    settings = get_settings()
    previous = settings.user_auth_enabled
    previous_cache_root = settings.media_cache_root
    settings.media_cache_root = str(tmp_path)
    settings.user_auth_enabled = True
    engine = create_engine('sqlite:///:memory:', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    training = TrainingSession(date=datetime.now().date(), notes='operator notes')
    db.add(training)
    db.flush()
    users, tokens, dives = {}, {}, {}
    for name in ('alice', 'bob', 'viewer'):
        user = AppUser(email=f'{name}@example.test', display_name=name, role='friend')
        db.add(user)
        db.flush()
        users[name] = user
        if name != 'viewer':
            diver = Diver(display_name=name, canonical_name=name, is_primary_user=name == 'alice')
            db.add(diver)
            db.flush()
            db.add(UserDiverAccess(user_id=user.id, diver_id=diver.id, access_kind='OWNER'))
            for visibility in ('public', 'private'):
                dive = Dive(session_id=training.id, dive_code='101B', performance='G', performance_numeric=3, height='3m', dive_datetime=datetime.now(), diver_id=diver.id, visibility=visibility, video_uuid=f'{name}-{visibility}-video', notes=f'{name} personal notes')
                db.add(dive)
                db.flush()
                dives[f'{name}-{visibility}'] = dive.id
                asset = PhotosAsset(video_uuid=dive.video_uuid)
                db.add(asset)
                db.flush()
                dive.photos_asset_id = asset.id
                media_path = tmp_path / f'{name}-{visibility}.mp4'
                media_path.write_bytes(b'cached test video')
                db.add(MediaCacheEntry(photos_asset_id=asset.id, media_key=f'{name}-{visibility}', rendition='proxy_360p', storage_path=str(media_path), size_bytes=17, content_type='video/mp4'))
                db.add(MediaRevision(video_uuid=dive.video_uuid, blob_sha256='a' * 64))
        db.commit()
        tokens[name] = create_session(db, user_id=user.id, ttl_seconds=3600)[0]
    db.expunge_all()

    def override():
        try:
            yield db
        finally:
            db.rollback()
            db.expunge_all()
    app.dependency_overrides[get_db] = override
    client = TestClient(app)
    def as_user(name):
        client.cookies.clear()
        client.cookies.set(settings.auth_cookie_name, tokens[name])
        return client
    yield db, as_user, dives, users, training.id
    client.close()
    app.dependency_overrides.clear()
    db.close()
    engine.dispose()
    settings.user_auth_enabled = previous
    settings.media_cache_root = previous_cache_root


def test_own_and_community_lists_and_direct_private_ids(workspace):
    db, login, dives, _, _ = workspace
    client = login('bob')
    own = client.get('/api/v1/dives').json()
    assert {row['id'] for row in own} == {dives['bob-public'], dives['bob-private']}
    community = client.get('/api/v1/dives?diver_scope=all').json()
    assert {row['id'] for row in community} == {dives['bob-public'], dives['bob-private'], dives['alice-public']}
    assert client.get(f"/api/v1/dives/{dives['alice-private']}").status_code == 404
    assert client.get(f"/api/v1/dives/{dives['alice-public']}").json()['can_manage'] is False
    assert 'notes' not in client.get(f"/api/v1/dives/{dives['alice-public']}").json()
    assert client.get(f"/api/v1/dives/{dives['bob-private']}").json()['can_manage'] is True


def test_library_history_dates_require_both_opt_in_and_ownership(workspace):
    db, login, dives, _, _ = workspace
    own = db.get(Dive, dives['bob-private'])
    occurrence = own.history_occurred_at.isoformat()
    own.dive_datetime = datetime(2025, 1, 1)
    db.commit()
    path = '/api/v1/dives/library?diver_scope=all&dive_code=101B'
    client = login('bob')
    assert all('history_occurred_at' not in row for row in client.get(path).json()['items'])
    response = client.get(path + '&history_dates=true')
    assert response.status_code == 200, response.text
    rows = {row['id']: row for row in response.json()['items']}
    assert rows[dives['bob-private']]['history_occurred_at'] == occurrence
    assert rows[dives['bob-private']]['dive_datetime'] != occurrence
    assert 'history_occurred_at' not in rows[dives['alice-public']]
    assert dives['alice-private'] not in rows


def test_ownership_writes_and_shared_session_protection(workspace):
    db, login, dives, _, session_id = workspace
    client = login('bob')
    assert client.put(f"/api/v1/dives/{dives['alice-public']}", json={'notes': 'changed'}).status_code == 403
    assert client.delete(f"/api/v1/dives/{dives['alice-public']}").status_code == 403
    assert client.put(f"/api/v1/dives/{dives['alice-private']}", json={'visibility': 'public'}).status_code == 404
    assert client.delete(f'/api/v1/sessions/{session_id}').status_code == 403
    response = client.put(f"/api/v1/dives/{dives['bob-private']}", json={'notes': 'my edit', 'visibility': 'public'})
    assert response.status_code == 200, response.text
    assert response.json()['notes'] == 'my edit'
    assert client.put(f"/api/v1/dives/{dives['bob-public']}", json={'person_name': 'alice'}).status_code == 403
    assert client.put(f"/api/v1/dives/{dives['bob-public']}", json={'visibility': 'unlisted'}).status_code == 422
    assert client.put(f"/api/v1/dives/{dives['bob-public']}", json={'visibility': None}).status_code == 422
    assert client.delete(f"/api/v1/dives/{dives['bob-public']}").status_code == 204
    assert login('alice').get(f"/api/v1/dives/{dives['alice-public']}").status_code == 200


def test_visibility_change_revokes_discovery_media_and_analytics(workspace):
    db, login, dives, users, session_id = workspace
    client = login('viewer')
    assert len(client.get('/api/v1/dives?diver_scope=all').json()) == 2
    assert client.get('/api/v1/dives').json() == []
    assert client.get('/api/v1/analytics/overall?diver_scope=all').json()['total_dives'] == 2
    assert client.get('/api/v1/media/alice-private-video/status').status_code == 404
    assert client.get('/api/v1/media/alice-public-video/status').status_code == 200
    # Prime the same all-divers analytics cache as different viewers.
    path = '/api/v1/dive-analysis/101B?diver_scope=all'
    owner_summary = login('alice').get(path)
    assert owner_summary.status_code == 200, owner_summary.text
    viewer_summary = login('viewer').get(path)
    assert viewer_summary.status_code == 200, viewer_summary.text
    assert owner_summary.json()['sample']['attempt_count'] == 3
    assert viewer_summary.json()['sample']['attempt_count'] == 2
    assert all(row['notes'] is None for row in viewer_summary.json()['attempts'])
    response = login('alice').put(f"/api/v1/dives/{dives['alice-public']}", json={'visibility': 'private'})
    assert response.status_code == 200, response.text
    client = login('viewer')
    assert client.get(f"/api/v1/dives/{dives['alice-public']}").status_code == 404
    assert client.get('/api/v1/media/alice-public-video/status').status_code == 404
    assert client.get(path).json()['sample']['attempt_count'] == 1
    sessions = client.get('/api/v1/sessions?diver_scope=all').json()
    assert sessions[0]['total_dives'] == 1
    assert 'notes' not in sessions[0]
    assert db.info.get('member_access') is None


def test_admin_capability_does_not_grant_other_dive_ownership(workspace):
    db, login, dives, users, _ = workspace
    user = db.get(AppUser, users['bob'].id)
    user.is_admin = True
    db.commit()
    client = login('bob')
    assert client.get(f"/api/v1/dives/{dives['alice-private']}").status_code == 404
    assert client.put(f"/api/v1/dives/{dives['alice-public']}", json={'notes': 'admin edit'}).status_code == 403


def test_no_anonymous_or_forged_machine_key_access(workspace):
    _, login, dives, _, _ = workspace
    client = login('viewer')
    client.cookies.clear()
    for path in ('/api/v1/dives?diver_scope=all', f"/api/v1/dives/{dives['alice-public']}", '/api/v1/sessions', '/api/v1/divers', '/api/v1/analytics/overall'):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={'X-API-Key': 'fake'}).status_code == 401


def test_cannot_create_dive_as_another_diver_or_attach_others_media(workspace):
    db, login, dives, users, session_id = workspace
    alice_id = db.query(Dive.diver_id).filter_by(id=dives['alice-public']).scalar()
    client = login('bob')
    body = {'session_id': session_id, 'dive_code': '101B', 'performance': 'G', 'performance_numeric': 3, 'height': '3m', 'dive_datetime': datetime.now().isoformat(), 'person_name': 'alice'}
    assert client.post('/api/v1/dives', json=body | {'diver_id': alice_id}).status_code == 403
    assert client.post('/api/v1/dives', json=body | {'video_uuid': 'alice-public-video'}).status_code == 403
    created = client.post('/api/v1/dives', json=body)
    assert created.status_code == 201, created.text
    assert created.json()['visibility'] == 'public'
    assert created.json()['diver_id'] != alice_id


def test_cached_video_poster_status_and_revision_follow_visibility(workspace):
    db, login, dives, users, _ = workspace
    asset_id = db.query(PhotosAsset.id).filter_by(video_uuid='alice-private-video').scalar()
    cache_id = db.query(MediaCacheEntry.id).filter_by(photos_asset_id=asset_id).scalar()
    revision_id = db.query(MediaRevision.id).filter_by(video_uuid='alice-private-video').scalar()
    client = login('alice')
    assert client.get(f'/api/v1/media/cache/{cache_id}/play').status_code == 200
    # Prime the shared backbone/status path as the owner first.
    assert client.post('/api/v1/media/status/batch', json={'video_uuids': ['alice-private-video']}).status_code == 200
    client = login('viewer')
    assert client.get('/api/v1/media/alice-private-video/status').status_code == 404
    assert client.post('/api/v1/media/alice-private-video/request', json={'rendition': 'poster'}).status_code == 404
    assert client.get(f'/api/v1/media/cache/{cache_id}/play').status_code == 404
    assert client.get(f'/api/v1/media/revisions/{revision_id}/play', follow_redirects=False).status_code == 404
    batch = client.post('/api/v1/media/status/batch', json={'video_uuids': ['alice-private-video', 'alice-public-video']})
    assert batch.status_code == 200, batch.text
    assert 'alice-private-video' not in batch.text
    assert 'alice-public-video' in batch.text
    # Direct service calls also enforce visibility, outside the request filter.
    viewer = db.get(AppUser, users['viewer'].id)
    revision = db.get(MediaRevision, revision_id)
    entry = db.get(MediaCacheEntry, cache_id)
    assert not can_user_access_media(db, viewer, revision).allowed
    assert not can_user_access_cache_entry(db, viewer, entry).allowed


def test_overview_cache_isolates_different_owners_with_same_dataset_revision(workspace):
    db, login, dives, _, _ = workspace
    # Both owners see three dives with the same latest public dive. Equal
    # count/max(id)/max(updated_at) stamps must still produce separate results.
    alice_private = db.get(Dive, dives['alice-private'])
    bob_private = db.get(Dive, dives['bob-private'])
    alice_private.performance = 'F'
    alice_private.performance_numeric = 0
    bob_private.performance = 'P'
    bob_private.performance_numeric = 4
    db.commit()
    path = '/api/v1/analytics/overall?diver_scope=all'
    alice = login('alice').get(path).json()
    bob = login('bob').get(path).json()
    assert alice['total_dives'] == bob['total_dives'] == 3
    assert alice['avg_performance'] != bob['avg_performance']


def test_unattributed_dives_are_quarantined_for_administrative_management(workspace):
    db, login, _, users, training_id = workspace
    unowned = Dive(session_id=training_id, visibility='private', dive_code='101B',
                   performance='G', performance_numeric=3, height='3m', dive_datetime=datetime.now())
    db.add(unowned)
    db.commit()
    dive_id = unowned.id
    assert login('viewer').get(f'/api/v1/dives/{dive_id}').status_code == 404
    assert login('alice').get(f'/api/v1/dives/{dive_id}').status_code == 404
    admin = db.get(AppUser, users['viewer'].id)
    admin.is_admin = True
    db.commit()
    client = login('viewer')
    result = client.get(f'/api/v1/dives/{dive_id}')
    assert result.status_code == 200
    assert result.json()['can_manage'] is True
    assert client.put(f'/api/v1/dives/{dive_id}', json={'notes': 'Needs attribution'}).status_code == 200
    assert client.delete(f'/api/v1/dives/{dive_id}').status_code == 204


def test_personal_journey_and_dd_scope_follow_account_bindings(workspace):
    _, login, _, _, _ = workspace
    for name in ('alice', 'bob'):
        client = login(name)
        journey = client.get('/api/v1/journey')
        assert journey.status_code == 200
        assert journey.json()['overview']['total_dives'] == 2
        dd = client.get('/api/v1/dd/overview')
        assert dd.status_code == 200
        assert dd.json()['summary']['attempt_count'] == 2
    assert login('viewer').get('/api/v1/dd/overview').json()['summary']['attempt_count'] == 0


def test_library_page_is_bounded_stable_and_filters_before_paging(workspace):
    db, login, dives, users, session_id = workspace
    owner_id = db.query(UserDiverAccess.diver_id).filter_by(user_id=users['bob'].id).scalar()
    timestamp = datetime(2026, 10, 11, 12)
    for index in range(120):
        db.add(Dive(session_id=session_id, diver_id=owner_id, dive_code='103B',
                    performance='G', performance_numeric=3, height='3m',
                    dive_datetime=timestamp, visibility='private', notes='needle' if index == 0 else None))
    db.commit()
    client = login('bob')
    first = client.get('/api/v1/dives/library?limit=100').json()
    assert len(first['items']) == 100
    assert first['next_cursor']
    second = client.get('/api/v1/dives/library', params={'limit': 100, 'cursor': first['next_cursor']}).json()
    assert second['next_cursor'] is None
    ids = [row['id'] for row in first['items'] + second['items']]
    assert len(ids) == len(set(ids)) == 122
    needle = client.get('/api/v1/dives/library?search_text=needle').json()
    assert len(needle['items']) == 1
    assert needle['items'][0]['notes'] == 'needle'
    assert login('viewer').get('/api/v1/dives/library?diver_scope=all&search_text=needle').json()['items'] == []
    assert client.get('/api/v1/dives/library?cursor=malformed').status_code == 422
    assert client.get('/api/v1/dives/library?limit=101').status_code == 422


def test_library_serialization_has_constant_ownership_query_count(workspace):
    from sqlalchemy import event
    db, login, dives, users, session_id = workspace
    owner_id = db.query(UserDiverAccess.diver_id).filter_by(user_id=users['bob'].id).scalar()
    for _ in range(110):
        db.add(Dive(session_id=session_id, diver_id=owner_id, dive_code='103B',
                    performance='G', performance_numeric=3, height='3m',
                    dive_datetime=datetime.now(), visibility='public'))
    db.commit()
    ownership_queries = []
    def record(conn, cursor, statement, parameters, context, many):
        if 'user_diver_access' in statement and 'FROM user_diver_access' in statement:
            ownership_queries.append(statement)
    engine = db.get_bind()
    event.listen(engine, 'before_cursor_execute', record)
    try:
        response = login('bob').get('/api/v1/dives/library?limit=100&diver_scope=all')
        assert response.status_code == 200, response.text
        assert len(response.json()['items']) == 100
        assert all(row['can_manage'] for row in response.json()['items'])
        assert len(ownership_queries) <= 4
    finally:
        event.remove(engine, 'before_cursor_execute', record)


def test_library_search_does_not_probe_other_members_private_notes(workspace):
    _, login, dives, _, _ = workspace
    assert login('bob').get('/api/v1/dives/library?diver_scope=all&search_text=alice%20personal').json()['items'] == []
    assert len(login('alice').get('/api/v1/dives/library?search_text=alice%20personal').json()['items']) == 2


def test_signed_status_urls_follow_request_visibility_before_signing(workspace, monkeypatch, tmp_path):
    from app.services import signed_media
    db, login, dives, users, _ = workspace
    monkeypatch.setenv('MEDIA_SIGNED_URLS_ENABLED', 'true')
    monkeypatch.setenv('MEDIA_SIGNING_SECRET', 'b' * 64)
    for entry in db.query(MediaCacheEntry).all():
        entry.checksum_sha256 = 'a' * 64
    # Exercise signed video, poster, thumb and animation fields, not only
    # the unsigned fallback covered by the earlier visibility regression.
    for uuid in ('alice-private-video', 'alice-public-video'):
        asset = db.query(PhotosAsset).filter_by(video_uuid=uuid).one()
        for rendition in ('poster', 'animated'):
            path = tmp_path / f'{uuid}-{rendition}.webp'
            path.write_bytes(b'visual')
            db.add(MediaCacheEntry(photos_asset_id=asset.id, media_key=f'{uuid}-{rendition}',
                rendition=rendition, storage_path=str(path), size_bytes=6, status='ready',
                checksum_sha256='c' * 64,
                thumb_storage_path=str(path) if rendition == 'poster' else None,
                thumb_checksum_sha256='c' * 64 if rendition == 'poster' else None))
    db.commit()
    signed_paths = []
    sign = signed_media.signed_url
    def record_sign(path, checksum):
        signed_paths.append(str(path))
        return sign(path, checksum)
    monkeypatch.setattr(signed_media, 'signed_url', record_sign)

    owner = login('alice')
    status = owner.get('/api/v1/media/alice-private-video/status')
    assert status.status_code == 200
    assert status.json()['playback_url'].startswith('/media/cache/signed/')
    assert status.json()['thumb_url'].startswith('/media/cache/signed/')
    batch = owner.post('/api/v1/media/status/batch', json={'video_uuids': ['alice-private-video']})
    assert batch.json()['alice-private-video']['animated_url'].startswith('/media/cache/signed/')

    # Including administrators: admin capability never grants other private
    # media, while public clips remain available to signed-in non-owners.
    bob = db.get(AppUser, users['bob'].id)
    bob.is_admin = True
    db.commit()
    for account in ('viewer', 'bob'):
        signed_paths.clear()
        client = login(account)
        assert client.get('/api/v1/media/alice-private-video/status').status_code == 404
        assert client.post('/api/v1/media/alice-private-video/request', json={'rendition': 'poster'}).status_code == 404
        assert signed_paths == []
        response = client.post('/api/v1/media/status/batch', json={
            'video_uuids': ['alice-private-video', 'alice-public-video']})
        assert response.status_code == 200
        assert set(response.json()) == {'alice-public-video'}
        assert response.json()['alice-public-video']['animated_url'].startswith('/media/cache/signed/')
        assert signed_paths and all('alice-private' not in path for path in signed_paths)
        library = client.get('/api/v1/dives/library', params={'diver_scope': 'all'})
        assert library.status_code == 200
        assert all(row['video_uuid'] != 'alice-private-video' for row in library.json()['items'])
        assert all('alice-private' not in path for path in signed_paths)
        public = client.get('/api/v1/media/alice-public-video/status')
        assert public.status_code == 200
        assert public.json()['playback_url'].startswith('/media/cache/signed/')

    # Removing the OWNER binding is effective on the next request even
    # after owner status/batch have primed the shared process caches.
    db.query(UserDiverAccess).filter_by(user_id=users['alice'].id).delete()
    db.commit()
    signed_paths.clear()
    former_owner = login('alice')
    assert former_owner.get('/api/v1/media/alice-private-video/status').status_code == 404
    assert former_owner.post('/api/v1/media/status/batch', json={
        'video_uuids': ['alice-private-video']}).json() == {}
    assert signed_paths == []
    former_owner.cookies.clear()
    assert former_owner.get('/api/v1/media/alice-private-video/status', headers={'X-API-Key': 'fake'}).status_code == 401
    assert former_owner.post('/api/v1/media/status/batch', json={
        'video_uuids': ['alice-private-video']}).status_code == 401
    assert signed_paths == []


def test_only_a_private_dive_hides_from_members_and_there_is_no_library_opt_out(workspace):
    db, login, dives, users, _ = workspace
    public_id, private_id = dives['alice-public'], dives['alice-private']
    owner = login('alice')
    assert 'library_sharing_enabled' not in owner.get('/api/v1/auth/me').json()
    assert owner.put('/api/v1/users/me/library-sharing', json={'enabled': False}).status_code in (404, 405)
    # Even an account still flagged off by an old opt-out shares its public dives.
    db.query(AppUser).filter_by(id=users['alice'].id).update({'library_sharing_enabled': False})
    db.commit()
    viewer = login('viewer')
    assert viewer.get(f'/api/v1/dives/{public_id}').status_code == 200
    assert viewer.get(f'/api/v1/evaluations/automatic/{public_id}/media/status').status_code == 200
    assert can_user_access_video(db, db.query(AppUser).filter_by(display_name='viewer').one(),
                                 'alice-public-video').allowed
    assert viewer.get(f'/api/v1/dives/{private_id}').status_code == 404


def test_dives_name_who_is_in_them_with_picture_and_profile(workspace):
    db, login, dives, users, session_id = workspace
    alice = db.get(AppUser, users['alice'].id)
    alice.display_name, alice.avatar_updated_at = 'Alice Martin', datetime(2026, 12, 1, 9, 30)
    unclaimed = Diver(display_name='GUI', canonical_name='gui')
    db.add(unclaimed)
    db.flush()
    unclaimed_id = unclaimed.id
    db.add(Dive(session_id=session_id, dive_code='103B', performance='G', performance_numeric=3, height='1m',
                dive_datetime=datetime.now(), diver_id=unclaimed.id, visibility='public'))
    db.commit()
    alice_diver = db.get(Dive, dives['alice-public']).diver_id
    client = login('bob')
    rows = {row['id']: row for row in client.get('/api/v1/dives?diver_scope=all').json()}
    assert rows[dives['alice-public']]['divers'] == [{
        'diver_id': alice_diver, 'display_name': 'Alice Martin', 'diver_name': 'alice',
        'user_id': users['alice'].id, 'avatar_url': f"/api/v1/users/{users['alice'].id}/avatar?v=2026-12-01T09:30:00",
        'avatar_hud': 'reticle'}]
    gui = next(row for row in rows.values() if row['dive_code'] == '103B')
    assert gui['divers'] == [{'diver_id': unclaimed_id, 'display_name': 'GUI', 'diver_name': 'GUI', 'user_id': None,
                              'avatar_url': None, 'avatar_hud': 'reticle'}]
    # One dive answers the same as the list.
    single = client.get(f"/api/v1/dives/{dives['alice-public']}").json()
    assert single['divers'] == rows[dives['alice-public']]['divers']


def test_a_synchro_dive_belongs_to_both_partners_without_sharing_its_management(workspace):
    from app.models.dive_sync_pair import DiveSyncPair

    db, login, dives, users, session_id = workspace
    alice_diver = db.get(Dive, dives['alice-public']).diver_id
    bob_diver = db.get(Dive, dives['bob-public']).diver_id

    def synchro(visibility, pair=None, conflict=False):
        dive = Dive(session_id=session_id, dive_code='5132D', performance='G', performance_numeric=3, height='3m',
                    dive_datetime=datetime.now(), diver_id=alice_diver, visibility=visibility, is_sync=True)
        db.add(dive)
        db.flush()
        if pair:
            db.add(DiveSyncPair(dive_id=dive.id, first_diver_id=pair[0], second_diver_id=pair[1], source='reviewed',
                                complete=None not in pair, conflict=conflict, caption_sha256='c' * 64,
                                latest_caption_sha256='c' * 64, evidence={}))
        return dive.id

    # Stored under Alice, the representative; Bob is first in the reviewed pair.
    private = synchro('private', (bob_diver, alice_diver))
    public = synchro('public', (alice_diver, bob_diver))
    disputed = synchro('private', (alice_diver, bob_diver), conflict=True)
    unknown = synchro('public', (alice_diver, None))
    unpaired = synchro('public')
    db.commit()

    bob = login('bob')
    mine = {row['id']: row for row in bob.get('/api/v1/dives').json()}
    assert {private, public} <= set(mine) and disputed not in mine
    assert mine[private]['can_manage'] is False and 'notes' not in mine[private]
    assert bob.get(f'/api/v1/dives/{private}').status_code == 200
    assert bob.put(f'/api/v1/dives/{private}', json={'notes': 'mine now'}).status_code == 403
    names = [person['display_name'] for person in mine[private]['divers']]
    assert names == ['alice', 'bob']  # the representative first
    assert [p['user_id'] for p in mine[private]['divers']] == [users['alice'].id, users['bob'].id]
    # A partner nobody identified is a placeholder, not a missing person.
    rows = {row['id']: row for row in bob.get('/api/v1/dives?diver_scope=all').json()}
    for dive_id in (unknown, unpaired):
        assert [p['display_name'] for p in rows[dive_id]['divers']] == ['alice', None]

    # Bob's profile shows the public one to others; the private one stays private.
    viewer = login('viewer')
    grid = {row['id'] for row in viewer.get(f"/api/v1/users/{users['bob'].id}/dives").json()['items']}
    assert public in grid and private not in grid
    assert viewer.get(f'/api/v1/dives/{private}').status_code == 404
    totals = viewer.get(f"/api/v1/users/{users['bob'].id}/codes").json()['totals']
    assert totals['attempt_count'] == 2  # his public dive and the public synchro


def test_profile_moments_are_the_latest_firsts_the_viewer_may_see(workspace):
    from datetime import timedelta

    db, login, dives, users, session_id = workspace
    alice_diver = db.get(Dive, dives['alice-public']).diver_id

    def dive(code, days_ago, visibility='public'):
        row = Dive(session_id=session_id, dive_code=code, performance='G', performance_numeric=3, height='3m',
                   dive_datetime=datetime.now() - timedelta(days=days_ago), diver_id=alice_diver, visibility=visibility)
        db.add(row)
        db.flush()
        return row.id

    dive('101B', 120)  # recorded history long before
    first = dive('107B', 3)
    dive('107B', 1)  # a second one is no moment
    hidden = dive('109C', 2, 'private')
    db.commit()

    seen = login('viewer').get(f"/api/v1/users/{users['alice'].id}/moments").json()['items']
    assert [(m['dive_id'], m['kind'], m['dive_code']) for m in seen] == [(first, 'first_dive', '107B')]
    own = login('alice').get(f"/api/v1/users/{users['alice'].id}/moments").json()['items']
    assert [m['dive_id'] for m in own] == [hidden, first]


def test_profile_moments_reach_firsts_behind_more_than_one_window(workspace, monkeypatch):
    from datetime import timedelta

    from app.api.v1 import users as users_api

    monkeypatch.setattr(users_api, 'MOMENT_SCAN', 3)
    db, login, dives, users, session_id = workspace
    alice_diver = db.get(Dive, dives['alice-public']).diver_id

    def dive(code, hours_ago):
        row = Dive(session_id=session_id, dive_code=code, performance='G', performance_numeric=3, height='3m',
                   dive_datetime=datetime.now() - timedelta(hours=hours_ago), diver_id=alice_diver,
                   visibility='public')
        db.add(row)
        db.flush()
        return row.id

    dive('101B', 24 * 120)  # recorded history long before
    first = dive('107B', 24 * 10)
    for hours in range(1, 8):  # seven newer repeats: more than two windows of three
        dive('107B', hours)
    db.commit()

    seen = login('viewer').get(f"/api/v1/users/{users['alice'].id}/moments").json()['items']
    assert [(m['dive_id'], m['kind']) for m in seen] == [(first, 'first_dive')]
