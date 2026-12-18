import json
from datetime import datetime
from fastapi.testclient import TestClient

from app.api.v1.updates import read_updates
from app.main import app
from app.models.user_auth import AppUser
from tests.test_member_dive_visibility import workspace


def joined(db, user, when):
    db.query(AppUser).filter_by(id=user.id).update({'created_at': when})
    db.commit()


def test_authenticated_updates_filter_admin_and_do_not_cache(workspace, monkeypatch, tmp_path):
    monkeypatch.setenv('MEDIA_CACHE_ROOT', str(tmp_path))
    notes = [dict(id='public', date='2026-10-05', title='Public', body='Public note', audience='all'),
             dict(id='operator', date='2026-10-05', title='Operator', body='Private note', audience='admin')]
    (tmp_path / 'release-notes.json').write_text(json.dumps(dict(schema=1, version='v1.2.3', frontend_sha='a' * 40, notes=notes)))
    db, login, _, users, _ = workspace
    joined(db, users['alice'], datetime(2026, 9, 1))
    with TestClient(app, base_url='https://testserver') as guest:
        assert guest.get('/api/v1/updates').status_code == 401
    response = login('alice').get('/api/v1/updates')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.json()['version'] == 'v1.2.3'
    assert [note['id'] for note in response.json()['notes']] == ['public']
    assert len(read_updates(True)['notes']) == 2
    assert 'audience' not in response.json()['notes'][0]


def test_missing_corrupt_and_oversized_manifests_are_quiet(monkeypatch, tmp_path):
    monkeypatch.setenv('MEDIA_CACHE_ROOT', str(tmp_path))
    assert read_updates(False)['notes'] == []
    for raw in ['invalid', '[]', '{}', 'x' * 200_001]:
        (tmp_path / 'release-notes.json').write_text(raw)
        assert read_updates(True)['notes'] == []


def test_new_accounts_only_see_notes_from_their_join_date(workspace, monkeypatch, tmp_path):
    monkeypatch.setenv('MEDIA_CACHE_ROOT', str(tmp_path))
    notes = [dict(id='old', date='2026-10-05', title='Old', body='Before joining', audience='all'),
             dict(id='same-day', date='2026-12-18', title='Same day', body='Joining day', audience='all'),
             dict(id='new', date='2026-12-20', title='New', body='After joining', audience='all')]
    (tmp_path / 'release-notes.json').write_text(json.dumps(dict(schema=1, version='v2', frontend_sha='b' * 40, notes=notes)))
    db, login, _, users, _ = workspace
    joined(db, users['alice'], datetime(2026, 12, 18, 10, 17))
    assert [note['id'] for note in login('alice').get('/api/v1/updates').json()['notes']] == ['same-day', 'new']
    assert [note['id'] for note in login('alice').get('/api/v1/bootstrap').json()['updates']['notes']] == ['same-day', 'new']
    assert len(read_updates(False)['notes']) == 3
