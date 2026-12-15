from datetime import datetime, timedelta

from app.models.dive import Dive
from app.models.diver import Diver
from app.models.session import Session
from app.models.session_video import SessionVideo
from tests.test_calendar_domain import TODAY, cal, flags


def test_media_counts_and_library_share_scope(cal, flags, monkeypatch):
    from app.services import evaluation_access

    monkeypatch.setattr(flags, 'shared_sessions_enabled', True)
    # The calendar schema has no evaluation_requests table; don't inherit the
    # process-wide "migrated" cache another test may have set.
    monkeypatch.setattr(evaluation_access, '_table_state', False)
    db = cal['db']
    owner = cal['users']['bob'].id
    diver = Diver(display_name='Member', canonical_name='member')
    a = Session(date=TODAY, calendar_occurrence_id=cal['occ']['ga'].id)
    b = Session(date=TODAY)
    c = Session(date=TODAY + timedelta(days=1))
    db.add_all([diver, a, b, c])
    db.flush()
    for session, code, visibility, lineup, height in [
        (a, '101A', 'public', False, '1m'), (a, '102B', 'private', False, '3m'),
        (a, '103B', 'public', True, '3m'), (b, '201C', 'public', False, '5m'),
    ]:
        db.add(Dive(session_id=session.id, diver_id=diver.id, dive_code=code,
                    visibility=visibility, is_lineup=lineup, height=height,
                    performance='G', performance_numeric=3, dive_datetime=datetime.utcnow()))
    for i, (session, status, hidden) in enumerate([(a, 'ready', False), (a, 'ready', True),
                                                    (a, 'pending', False), (c, 'ready', False)]):
        db.add(SessionVideo(owner_user_id=owner, session_id=session.id, status=status,
                            hidden=hidden, bucket='test', object_key=str(i)))
    db.commit()
    aid, bid, cid = a.id, b.id, c.id
    client = cal['login']('alice')
    url = f'/api/v1/calendar/media?start={TODAY}&end={TODAY + timedelta(days=2)}'
    def counts():
        response = client.get(url)
        assert response.status_code == 200, response.text
        return {r['session_id']: (r['clips'], r['recordings']) for r in response.json()['items']}
    assert counts() == {aid: (1, 1), bid: (1, 0), cid: (0, 1)}
    exact = client.get('/api/v1/calendar/media', params={'session_id': aid}).json()['items']
    assert [(r['session_id'], r['clips'], r['recordings']) for r in exact] == [(aid, 1, 1)]
    assert client.get('/api/v1/calendar/media', params={'session_id': 999999}).json()['items'] == []
    params = dict(session_id=aid, diver_scope='all')
    path = '/api/v1/dives/library'
    assert [r['dive_code'] for r in client.get(path, params=params).json()['items']] == ['101A']
    assert client.get(path + '/facets', params=params).json()['heights'] == ['1m']
    assert [r['dive_code'] for r in client.get(path + '/codes', params=params).json()['codes']] == ['101A']
    cal['login']('admin')
    assert counts()[aid][1] == 2  # Admins can see hidden recordings, not pending ones.
    cal['login']('bob')
    assert counts()[aid] == (1, 2)
    monkeypatch.setattr(flags, 'shared_sessions_enabled', False)
    assert counts() == {aid: (1, 0), bid: (1, 0)}


def test_standalone_day_and_window_boundaries(cal, flags, monkeypatch):
    monkeypatch.setattr(flags, 'shared_sessions_enabled', True)
    db = cal['db']
    owner = cal['users']['bob'].id
    expected = {}
    for i, offset in enumerate([-1, 0, 0, 1]):
        session = Session(date=TODAY + timedelta(days=offset),
                          calendar_occurrence_id=cal['occ']['ga'].id if i == 2 else None)
        db.add(session)
        db.flush()
        if offset == 0:
            expected[session.id] = i == 1
        db.add(SessionVideo(owner_user_id=owner, session_id=session.id, status='ready',
                            bucket='test', object_key=str(i)))
    db.commit()
    client = cal['login']('alice')
    url = f'/api/v1/calendar/media?start={TODAY}&end='
    data = client.get(url + str(TODAY + timedelta(days=1))).json()['items']
    assert {row['session_id']: row['standalone'] for row in data} == expected
    assert all(row['recordings'] == 1 and row['clips'] == 0 for row in data)
    assert client.get(url + str(TODAY)).status_code == 422
    assert client.get(url + str(TODAY + timedelta(days=101))).status_code == 422


def test_calendar_token_and_private_session_are_not_library_grants(cal):
    from app.services.calendar_tokens import create_token

    db = cal['db']
    token, _ = create_token(db, user_id=cal['users']['alice'].id, name='test', scope='calendar:read')
    session = Session(date=TODAY)
    diver = Diver(display_name='Private', canonical_name='private')
    db.add_all([session, diver])
    db.flush()
    sid = session.id
    db.add(Dive(session_id=sid, diver_id=diver.id, dive_code='101A', visibility='private',
                is_lineup=False, height='1m', performance='G', performance_numeric=3,
                dive_datetime=datetime.utcnow()))
    db.commit()
    client = cal['login']('alice')
    url = f'/api/v1/calendar/media?session_id={sid}'
    assert client.get(url, headers={'Authorization': f'Bearer {token}'}).status_code == 403
    assert client.get(url).json()['items'] == []
    assert client.get(f'/api/v1/dives/library?session_id={sid}&diver_scope=all').json()['items'] == []


def test_media_pages_by_session_without_truncating_counts(cal, flags, monkeypatch):
    monkeypatch.setattr(flags, 'shared_sessions_enabled', True)
    db = cal['db']
    owner = cal['users']['bob'].id
    diver = Diver(display_name='Pager', canonical_name='pager')
    sessions = [Session(date=TODAY + timedelta(days=i)) for i in range(5)]
    db.add_all([diver, *sessions])
    db.flush()
    expected = {}
    for i, session in enumerate(sessions):
        clips = 0 if i == 1 else i + 1  # session 1 has a recording only
        for n in range(clips):
            db.add(Dive(session_id=session.id, diver_id=diver.id, dive_code='101A', visibility='public',
                        is_lineup=False, height='1m', performance='G', performance_numeric=3,
                        dive_datetime=datetime.utcnow()))
        recordings = 1 if i in (1, 4) else 0
        if recordings:
            db.add(SessionVideo(owner_user_id=owner, session_id=session.id, status='ready',
                                bucket='test', object_key=f'page-{i}'))
        expected[session.id] = (clips, recordings)
    db.commit()
    client = cal['login']('alice')
    params = dict(start=str(TODAY), end=str(TODAY + timedelta(days=5)), limit=2)
    seen, cursor, pages = {}, None, 0
    while True:
        response = client.get('/api/v1/calendar/media', params={**params, **({'cursor': cursor} if cursor else {})})
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body['items']) <= 2
        pages += 1
        for row in body['items']:
            assert row['session_id'] not in seen
            seen[row['session_id']] = (row['clips'], row['recordings'])
        cursor = body['next_cursor']
        if cursor is None:
            break
    assert seen == expected
    assert pages == 3
    assert client.get('/api/v1/calendar/media', params={**params, 'limit': 201}).status_code == 422
