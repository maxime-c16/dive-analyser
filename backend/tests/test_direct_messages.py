from uuid import uuid4
from pydantic import SecretStr
from tests.test_member_dive_visibility import workspace
from app.models.direct_message import Conversation, DirectMessage, MessageReceipt, ConversationParticipant
from app.models.notification import Notification


def start(login, users):
    response = login('alice').post('/api/v1/messages/conversations', json={'user_id': users['bob'].id})
    assert response.status_code == 200, response.text
    return response.json()['id']


def send(client, cid, **data):
    return client.post(f'/api/v1/messages/conversations/{cid}/messages', json={'client_id': str(uuid4()), **data})


def test_membership_idempotency_text_and_private_notifications(workspace):
    db, login, dives, users, _ = workspace
    cid = start(login, users)
    assert login('bob').post('/api/v1/messages/conversations', json={'user_id': users['alice'].id}).json()['id'] == cid
    url = f'/api/v1/messages/conversations/{cid}'
    client = login('alice')
    key = str(uuid4())
    payload = dict(client_id=key, body='Private conversation @bob', mentions=[dict(user_id=users['bob'].id, start=21, end=25)])
    response = client.post(url + '/messages', json=payload)
    assert response.status_code == 201, response.text
    row = response.json()
    assert client.post(url + '/messages', json=payload).json()['id'] == row['id']
    assert db.query(DirectMessage).count() == 1
    note = db.query(Notification).filter_by(type='direct_message').one()
    assert note.user_id == users['bob'].id and note.conversation_id == cid
    assert 'Private conversation' not in note.body
    for suffix in ('', '/messages'):
        assert login('viewer').get(url + suffix).status_code == 404
    assert login('viewer').get('/api/v1/messages/conversations').json()['items'] == []
    assert send(login('viewer'), cid, body='Intrusion').status_code == 404
    assert login('viewer').put(url + f"/messages/{row['id']}/reaction", json={'reacted': True}).status_code == 404
    assert login('viewer').post(url + '/receipts', json={'message_ids': [row['id']], 'read': True}).status_code == 404
    assert login('alice').post(url + '/messages', json={'client_id': str(uuid4()), 'body': ''}).status_code == 422
    assert login('alice').post('/api/v1/messages/conversations', json={'user_id': users['alice'].id}).status_code == 422
    client.cookies.clear()
    assert client.get(url + '/messages').status_code == 401


def test_honest_monotonic_receipts_and_reactions(workspace):
    db, login, _, users, _ = workspace
    cid = start(login, users)
    url = f'/api/v1/messages/conversations/{cid}'
    message = send(login('alice'), cid, body='Hello').json()
    assert message['receipts'][0]['delivered_at'] is None
    assert login('bob').get(url + '/messages').status_code == 200
    receipt = db.query(MessageReceipt).one()
    assert receipt.delivered_at is None and receipt.read_at is None
    client = login('bob')
    assert client.post(url + '/receipts', json={'message_ids': [message['id']], 'read': False}).status_code == 204
    delivered = login('alice').get(url + '/messages').json()['items'][0]['receipts'][0]
    assert delivered['delivered_at'] and delivered['read_at'] is None
    assert login('alice').post(url + '/receipts', json={'message_ids': [message['id']], 'read': True}).status_code == 404
    for _ in range(2):
        assert login('bob').post(url + '/receipts', json={'message_ids': [message['id']], 'read': True}).status_code == 204
    read = login('alice').get(url + '/messages').json()['items'][0]['receipts'][0]
    assert read['delivered_at'] == delivered['delivered_at'] and read['read_at'] >= read['delivered_at']
    assert login('bob').get('/api/v1/messages/conversations').json()['items'][0]['unread_count'] == 0
    for _ in range(2):
        reaction = login('bob').put(url + f"/messages/{message['id']}/reaction", json={'reacted': True})
        assert reaction.json()['reactions'] == [dict(user_id=users['bob'].id, emoji='❤️')]
    assert login('bob').put(url + f"/messages/{message['id']}/reaction", json={'reacted': False}).json()['reactions'] == []


def test_dive_cards_do_not_grant_access_and_redact_after_revocation(workspace):
    db, login, dives, users, _ = workspace
    cid = start(login, users)
    url = f'/api/v1/messages/conversations/{cid}'
    assert send(login('alice'), cid, dive_id=dives['alice-private']).status_code == 404
    message = send(login('alice'), cid, dive_id=dives['alice-public']).json()
    assert message['dive']['available'] is True
    assert login('bob').get(url + '/messages').json()['items'][0]['dive']['id'] == dives['alice-public']
    assert login('alice').put(f"/api/v1/dives/{dives['alice-public']}", json={'visibility': 'private'}).status_code == 200
    assert login('bob').get(url + '/messages').json()['items'][0]['dive'] == dict(available=False)
    assert login('bob').get('/api/v1/messages/conversations').json()['items'][0]['latest']['dive'] == dict(available=False)
    assert login('alice').get(url + '/messages').json()['items'][0]['dive']['available'] is True
    # Text and receipts remain visible to members after a card loses access.
    assert send(login('bob'), cid, body='Still here').status_code == 201


def test_message_pagination_and_origin_guard(workspace):
    db, login, _, users, _ = workspace
    cid = start(login, users)
    client = login('alice')
    url = f'/api/v1/messages/conversations/{cid}'
    assert client.post(url + '/messages', headers={'Origin': 'https://evil.test'}, json={'client_id': str(uuid4()), 'body': 'CSRF'}).status_code == 403
    db.add_all([DirectMessage(conversation_id=cid, sender_id=users['alice'].id, client_id=str(uuid4()), body=str(i)) for i in range(55)])
    db.commit()
    first = client.get(url + '/messages').json()
    second = client.get(url + f"/messages?before={first['next_before']}").json()
    assert len(first['items']) == 50 and len(second['items']) == 5
    assert len({m['id'] for m in first['items'] + second['items']}) == 55
    assert first['items'][0]['id'] < first['items'][-1]['id']
    assert second['next_before'] is None


def test_unread_count_aggregates_beyond_inbox_pages(workspace):
    db, login, _, users, _ = workspace
    alice, bob = users['alice'], users['bob']
    conversations = [Conversation(kind='direct', direct_key=f'{alice.id}:{bob.id}:{i}') for i in range(251)]
    db.add_all(conversations)
    db.commit()
    db.add_all([ConversationParticipant(conversation_id=c.id, user_id=u.id) for c in conversations for u in (alice, bob)])
    db.commit()
    db.add_all([DirectMessage(conversation_id=c.id, sender_id=bob.id, client_id=str(uuid4()), body='ping') for c in conversations])
    db.commit()
    ids = [c.id for c in conversations]
    db.add_all([MessageReceipt(message_id=m.id, user_id=alice.id) for m in db.query(DirectMessage).filter(DirectMessage.conversation_id.in_(ids))])
    db.commit()
    client = login('alice')
    # Even the largest inbox page (50) cannot reach row 251 in five pages.
    assert len(client.get('/api/v1/messages/conversations?limit=50').json()['items']) == 50
    assert client.get('/api/v1/messages/unread-count').json()['unread_count'] == 251
    assert login('bob').get('/api/v1/messages/unread-count').json()['unread_count'] == 0
    # login() swaps the shared client cookie, so sign back in as alice.
    client = login('alice')
    cid = client.get('/api/v1/messages/conversations').json()['items'][0]['id']
    visible = [m['id'] for m in client.get(f'/api/v1/messages/conversations/{cid}/messages').json()['items']]
    # Reading one conversation decrements the aggregate.
    assert client.post(f'/api/v1/messages/conversations/{cid}/receipts', json={'message_ids': visible, 'read': True}).status_code == 204
    assert client.get('/api/v1/messages/unread-count').json()['unread_count'] == 250


def test_groups_are_created_shared_and_left(workspace):
    db, login, _, users, _ = workspace
    url = '/api/v1/messages/conversations/group'
    alice = login('alice')
    assert alice.post(url, json={'user_ids': [users['bob'].id]}).status_code == 422
    assert alice.post(url, json={'user_ids': [users['bob'].id, users['alice'].id]}).status_code == 422
    assert alice.post(url, json={'user_ids': [users['bob'].id, 999999]}).status_code == 404
    response = alice.post(url, json={'user_ids': [users['bob'].id, users['viewer'].id, users['bob'].id]})
    assert response.status_code == 201, response.text
    gid = response.json()['id']
    # Groups are never deduplicated, unlike direct conversations.
    assert alice.post(url, json={'user_ids': [users['bob'].id, users['viewer'].id]}).json()['id'] != gid
    assert db.query(ConversationParticipant).filter_by(conversation_id=gid).count() == 3

    assert send(login('alice'), gid, body='Entraînement jeudi ?').status_code == 201
    for name in ('bob', 'viewer'):
        inbox = login(name).get('/api/v1/messages/conversations').json()['items']
        group = next(item for item in inbox if item['id'] == gid)
        assert group['kind'] == 'group' and len(group['members']) == 3 and group['unread_count'] == 1
    assert login('bob').get('/api/v1/messages/unread-count').json()['unread_count'] == 1

    assert login('bob').post(f'/api/v1/messages/conversations/{gid}/leave').status_code == 204
    assert all(item['id'] != gid for item in login('bob').get('/api/v1/messages/conversations').json()['items'])
    assert login('bob').get(f'/api/v1/messages/conversations/{gid}').status_code == 404
    assert login('bob').get('/api/v1/messages/unread-count').json()['unread_count'] == 0
    assert send(login('bob'), gid, body='Encore là ?').status_code == 404
    assert len(login('alice').get(f'/api/v1/messages/conversations/{gid}').json()['members']) == 2
    assert send(login('viewer'), gid, body='Oui !').status_code == 201

    direct = start(login, users)
    assert login('alice').post(f'/api/v1/messages/conversations/{direct}/leave').status_code == 409
    assert login('alice').post(f'/api/v1/messages/conversations/{gid}/leave', headers={'Origin': 'https://evil.test'}).status_code == 403


def test_any_group_member_names_the_group(workspace):
    _, login, _, users, _ = workspace
    created = login('alice').post('/api/v1/messages/conversations/group', json={'user_ids': [users['bob'].id, users['viewer'].id], 'title': '  Squad   3m  '})
    assert created.status_code == 201, created.text
    gid = created.json()['id']
    url = f'/api/v1/messages/conversations/{gid}'
    assert login('bob').get(url).json()['title'] == 'Squad 3m'
    # Any member renames; everyone sees it in the inbox and the details.
    assert login('viewer').put(url + '/title', json={'title': 'Jeudi 18h'}).json() == {'title': 'Jeudi 18h'}
    inbox = login('alice').get('/api/v1/messages/conversations').json()['items']
    assert next(item for item in inbox if item['id'] == gid)['title'] == 'Jeudi 18h'
    assert login('bob').put(url + '/title', json={'title': '   '}).json() == {'title': None}
    assert login('alice').get(url).json()['title'] is None
    assert login('bob').put(url + '/title', json={'title': 'x' * 61}).status_code == 422
    assert login('bob').put(url + '/title', json={'title': 'Hack'}, headers={'Origin': 'https://evil.test'}).status_code == 403
    # Leaving revokes renaming; direct conversations have no name.
    assert login('bob').post(url + '/leave').status_code == 204
    assert login('bob').put(url + '/title', json={'title': 'Encore'}).status_code == 404
    direct = start(login, users)
    assert login('alice').put(f'/api/v1/messages/conversations/{direct}/title', json={'title': 'Nope'}).status_code == 409
    assert login('alice').get(f'/api/v1/messages/conversations/{direct}').json()['title'] is None


def test_official_message_round_trip_and_shared_inbox(workspace):
    db, login, _, users, _ = workspace
    alice, bob, viewer = (users[name].id for name in ('alice', 'bob', 'viewer'))
    from app.models.user_auth import AppUser

    db.get(AppUser, alice).is_admin = True
    db.commit()
    official = '/api/v1/messages/official'
    assert login('viewer').post(official + '/conversations', json={'user_id': bob}).status_code == 403
    assert login('viewer').get('/api/v1/messages/conversations?official=true').status_code == 403

    draft = login('alice').post(official + '/conversations', json={'user_id': bob})
    assert draft.status_code == 200
    cid = draft.json()['id']
    url = f'/api/v1/messages/conversations/{cid}'
    payload = {'user_id': bob, 'body': 'Bienvenue !', 'client_id': str(uuid4())}
    assert login('bob').get(url).status_code == 404
    assert login('bob').get('/api/v1/messages/conversations').json()['items'] == []
    admin = login('alice')
    assert admin.post(official + '/send', json=payload, headers={'Origin': 'https://evil.test'}).status_code == 403
    posted = admin.post(official + '/send', json=payload)
    assert posted.status_code == 201, posted.text
    message_id = posted.json()['id']
    assert posted.json()['conversation_id'] == cid
    assert admin.post(official + '/send', json=payload).json()['id'] == message_id
    assert login('viewer').get(url).status_code == 404

    recipient = login('bob')
    thread = recipient.get(url).json()
    assert thread['official'] is True
    assert thread['team_operator'] is False
    identity = next(m for m in thread['members'] if m['user_id'] != bob)
    assert identity['display_name'] == 'Équipe Dive Analyser'
    assert recipient.get(url + '/messages').json()['items'][0]['sender_id'] == identity['user_id']
    assert db.get(DirectMessage, message_id).sender_id == alice
    note = db.query(Notification).filter_by(conversation_id=cid).one()
    assert note.body == 'Équipe Dive Analyser sent you a message.'
    assert recipient.post(url + '/receipts', json={'message_ids': [message_id], 'read': True}).status_code == 204
    reply = send(recipient, cid, body='Merci !')
    assert reply.status_code == 201, reply.text

    db.get(AppUser, viewer).is_admin = True
    db.commit()
    second_admin = login('viewer')
    assert second_admin.get('/api/v1/messages/conversations').json()['items'] == []
    inbox = second_admin.get('/api/v1/messages/conversations?official=true').json()['items']
    assert [(row['id'], row['unread_count']) for row in inbox] == [(cid, 1)]
    assert second_admin.get('/api/v1/messages/unread-count').json()['unread_count'] == 1
    history = second_admin.get(url + '/messages').json()['items']
    assert [row['sender_id'] for row in history] == [viewer, bob]
    assert second_admin.post(url + '/receipts', json={'message_ids': [reply.json()['id']], 'read': True}).status_code == 204
    assert login('alice').get('/api/v1/messages/conversations?official=true').json()['items'][0]['unread_count'] == 0
    assert login('alice').get('/api/v1/messages/unread-count').json()['unread_count'] == 0
    private_id = start(login, users)
    assert login('viewer').get(f'/api/v1/messages/conversations/{private_id}/messages').status_code == 404


def test_official_bearer_only_authorizes_sends(workspace, monkeypatch):
    from app.config import get_settings
    from app.models.user_auth import AppUser

    db, login, _, users, _ = workspace
    alice, bob = users['alice'].id, users['bob'].id
    db.get(AppUser, alice).is_admin = True
    db.commit()
    settings = get_settings()
    token = str(uuid4())
    monkeypatch.setattr(settings, 'official_message_api_token', SecretStr(token))
    monkeypatch.setattr(settings, 'official_message_api_actor_id', alice)
    headers = {'Authorization': f'Bearer {token}'}
    client = login('alice')
    client.cookies.clear()
    url = '/api/v1/messages/official/send'
    payload = {'user_id': bob, 'body': 'Bienvenue !', 'client_id': str(uuid4())}
    assert client.post(url, json=payload, headers={'Authorization': 'Bearer wrong'}).status_code == 401
    result = client.post(url, json=payload, headers=headers)
    assert result.status_code == 201, result.text
    assert client.get('/api/v1/messages/conversations?official=true', headers=headers).status_code == 401
    assert client.post('/api/v1/messages/official/conversations', json={'user_id': bob}, headers=headers).status_code == 401
    db.get(AppUser, alice).is_admin = False
    db.commit()
    assert client.post(url, json=payload, headers=headers).status_code == 403
