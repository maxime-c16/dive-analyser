"""Follow-up club emails: who is due what, once, and what their links record."""
from datetime import datetime, timedelta

import pytest

from app.models.dive import Dive
from app.models.diver import Diver
from app.models.dive_social import ClubEmailLog, DiveLike, DiveReaction, SessionVote
from app.models.user_auth import AppUser
from app.services import club_followups, dive_reactions
from app.services.dive_access import unscoped_reads
from tests.test_dive_reactions import _photo
from tests.test_member_dive_visibility import workspace

APP = 'https://app.test'


@pytest.fixture()
def pictures(monkeypatch):
    """Every plongeon has a poster."""
    monkeypatch.setattr(club_followups, '_photos', lambda db, dives: {d.id: _photo('teal') for d in dives})


def _html(due):
    return due.message.get_body(('html',)).get_content()


def _delivered(db, users, session_id, ago):
    for user in users:
        club_followups.log(db, user.id, 'session', session_id, datetime.utcnow() - ago)


def test_reactions_email_waits_for_the_burst_then_goes_once(workspace, pictures):
    db, login, dives, users, _ = workspace
    alice, now = users['alice'], datetime.utcnow()
    assert login('bob').put(f"/api/v1/dives/{dives['alice-public']}/like", json={'liked': True}).status_code == 200
    assert club_followups.recipients(db, now) == [alice.id]
    assert club_followups.due_for(db, alice, now, APP) is None  # still settling

    later = now + timedelta(hours=1)
    due = club_followups.due_for(db, alice, later, APP)
    assert (due.kind, due.message['Subject']) == ('reactions', '[Dive Analyser] Ton 101B a fait réagir bob')
    body = _html(due)
    assert f"{APP}/dives?clip={dives['alice-public']}" in body
    # Something of bob's to answer with, and never his private plongeon.
    assert f"d={dives['bob-public']}&amp;k=like" in body and f"d={dives['bob-private']}&" not in body

    club_followups.log(db, alice.id, due.kind, due.ref, later)
    assert club_followups.due_for(db, alice, later + timedelta(hours=1), APP) is None
    assert club_followups.due_for(db, alice, later + timedelta(days=1), APP) is None  # nothing new since
    assert club_followups.due_for(db, users['bob'], later, APP) is None


def test_reactions_email_names_three_people_and_counts_the_rest(workspace, pictures):
    db, _login, dives, users, _ = workspace
    alice, now = users['alice'], datetime.utcnow()
    for index in range(9):
        fan = AppUser(email=f'fan{index}@example.test', display_name=f'fan{index}', role='friend')
        db.add(fan)
        db.flush()
        db.add(DiveReaction(dive_id=dives['alice-public'], user_id=fan.id, kind='propre',
                            created_at=now - timedelta(minutes=50 - index)))
    db.commit()
    due = club_followups.due_for(db, alice, now, APP)
    assert due.message['Subject'] == '[Dive Analyser] Ton 101B a fait réagir fan8, fan7, fan6 et 6 autres'
    body = _html(due)
    assert body.count('✨ Propre') == 6 and '+ 3 autres' in body


def test_the_e2e_test_account_never_reacts_in_an_email_nor_receives_one(workspace, pictures):
    db, _login, dives, users, _ = workspace
    alice, now = users['alice'], datetime.utcnow()
    robot = AppUser(email='e2e-regression@local', display_name='e2e-regression', role='friend')
    fan = AppUser(email='fan@example.test', display_name='fan', role='friend')
    db.add_all([robot, fan])
    db.flush()
    db.add_all([DiveReaction(dive_id=dives['alice-public'], user_id=robot.id, kind='propre', created_at=now - timedelta(hours=1)),
                DiveLike(dive_id=dives['alice-public'], user_id=robot.id, created_at=now - timedelta(hours=1))])
    db.commit()
    assert club_followups.due_for(db, alice, now, APP) is None  # only the robot tapped
    db.add(DiveReaction(dive_id=dives['alice-public'], user_id=fan.id, kind='propre', created_at=now - timedelta(minutes=50)))
    db.commit()
    due = club_followups.due_for(db, alice, now, APP)
    assert due.message['Subject'] == '[Dive Analyser] Ton 101B a fait réagir fan'
    assert 'e2e-regression' not in _html(due)
    assert club_followups.is_test_account(robot) and not club_followups.is_test_account(fan)
    assert club_followups.due_for(db, robot, now + timedelta(days=1), APP) is None


def test_vote_then_result_follow_a_delivery(workspace, pictures, monkeypatch):
    db, login, dives, users, session_id = workspace
    alice, bob, now = users['alice'], users['bob'], datetime.utcnow()
    with unscoped_reads(db):
        assert [(d.id, name) for d, name in club_followups.candidates(db, bob, session_id)] == [(dives['alice-public'], 'alice')]
        assert club_followups.vote(db, bob, now, APP) is None  # never delivered
        _delivered(db, [alice, bob], session_id, timedelta(days=1))
        assert club_followups.vote(db, bob, now, APP) is None  # a vote needs two candidates
        public = db.get(Dive, dives['alice-public'])
        other = db.get(Dive, dives['alice-private'])
    real_candidates = club_followups.candidates
    monkeypatch.setattr(club_followups, 'candidates', lambda *args, **kwargs: [(public, 'alice'), (other, 'carol')])
    due = club_followups.due_for(db, bob, now, APP)
    assert (due.kind, due.ref) == ('vote', str(session_id))
    assert f"d={dives['alice-public']}&amp;k=vote" in _html(due)
    club_followups.log(db, bob.id, 'vote', session_id, now - timedelta(hours=1))
    monkeypatch.setattr(club_followups, 'candidates', real_candidates)

    token = dive_reactions.mint_email_token(db, bob.id)
    db.commit()
    client = login('bob')
    client.cookies.clear()

    def vote(dive):
        return client.post('/api/v1/email-actions/reaction', json={'token': token, 'dive_id': dives[dive], 'kind': 'vote'})

    assert vote('bob-public').status_code == 409
    # Only someone who got that session's vote email can vote.
    carol_token = dive_reactions.mint_email_token(db, users['viewer'].id)
    db.commit()
    assert client.post('/api/v1/email-actions/reaction', json={
        'token': carol_token, 'dive_id': dives['alice-public'], 'kind': 'vote'}).status_code == 404
    assert vote('alice-private').status_code == 404
    for _ in range(2):
        response = vote('alice-public')
        assert response.status_code == 200 and response.json()['label'] == 'A voté'
    db.expire_all()
    assert [(v.user_id, v.dive_id) for v in db.query(SessionVote)] == [(bob.id, dives['alice-public'])]
    assert db.query(DiveLike).count() == 0  # a vote is not a like

    with unscoped_reads(db):
        assert club_followups.winner(db, session_id) is None  # one vote is not a result
    # Once the result can go out, the poll is closed.
    db.query(ClubEmailLog).filter_by(user_id=bob.id, kind='vote').update({'sent_at': now - timedelta(days=1)})
    db.commit()
    assert vote('alice-public').status_code == 404
    db.add(SessionVote(session_id=session_id, user_id=users['viewer'].id, dive_id=dives['alice-public']))
    db.commit()
    mine = club_followups.due_for(db, alice, now, APP)
    assert (mine.kind, mine.message['Subject']) == ('result', '[Dive Analyser] Ton 101B rafle le plongeon du jour (2 voix)')
    db.query(ClubEmailLog).filter_by(user_id=bob.id, kind='vote').update({'sent_at': now - timedelta(days=2)})
    db.commit()
    theirs = club_followups.due_for(db, bob, now, APP)
    assert theirs.message['Subject'] == '[Dive Analyser] alice rafle le plongeon du jour (101B, 2 voix)'


def test_vote_candidates_are_one_per_plongeur_however_many_plongeons(workspace):
    db, _login, dives, users, session_id = workspace
    carol = Diver(display_name='carol', canonical_name='carol')
    db.add(carol)
    db.flush()
    alice_diver = db.get(Dive, dives['alice-public']).diver_id
    # Alice's 250 better plongeons must not crowd carol out of the vote.
    db.add_all(Dive(session_id=session_id, dive_code='105B', performance='P', performance_numeric=4, height='3m',
                    dive_datetime=datetime.now(), diver_id=alice_diver, visibility='public') for _ in range(250))
    db.add(Dive(session_id=session_id, dive_code='101B', performance='B', performance_numeric=1, height='3m',
                dive_datetime=datetime.now(), diver_id=carol.id, visibility='public'))
    db.commit()
    with unscoped_reads(db):
        found = club_followups.candidates(db, users['bob'], session_id)
    assert [(d.performance, name) for d, name in found] == [('P', 'alice'), ('B', 'carol')]


def test_then_now_needs_a_better_plongeon_months_later(workspace, pictures):
    db, _login, dives, users, session_id = workspace
    bob, now = users['bob'], datetime.utcnow()
    _delivered(db, [bob], session_id, timedelta(days=4))
    assert club_followups.due_for(db, bob, now, APP) is None  # nothing to compare with
    with unscoped_reads(db):
        current = db.get(Dive, dives['bob-public'])
        before = Dive(session_id=session_id, diver_id=current.diver_id, dive_code='101B', height='3m', performance='M',
                      performance_numeric=2, dive_datetime=current.dive_datetime - timedelta(days=95), visibility='private',
                      video_uuid='bob-before')
        db.add(before)
        db.commit()
    due = club_followups.due_for(db, bob, now, APP)
    assert (due.kind, due.message['Subject']) == ('then_now', '[Dive Analyser] Regarde ton 101B, 3 mois après')
    assert f'{APP}/compare?a={before.id}&amp;b=' in _html(due)
    club_followups.log(db, bob.id, due.kind, due.ref, now)
    assert club_followups.due_for(db, bob, now + timedelta(days=2), APP) is None


def test_answer_link_needs_a_valid_token_and_a_visible_session(workspace):
    db, login, _dives, users, _ = workspace
    client = login('bob')
    client.cookies.clear()
    token = dive_reactions.mint_email_token(db, users['bob'].id)
    db.commit()
    for raw in (token, 'nope'):
        response = client.post('/api/v1/email-actions/interest', json={'token': raw, 'occurrence_id': 999, 'state': 'interested'})
        assert response.status_code == 404


def test_preview_sends_the_due_emails_to_the_admin_only_and_keeps_nothing(workspace, pictures, monkeypatch):
    from argparse import Namespace
    from types import SimpleNamespace

    from app.models.dive_social import EmailActionToken
    from scripts import send_club_emails

    db, login, dives, users, _ = workspace
    bob_id = users['bob'].id
    admin = db.get(AppUser, users['viewer'].id)
    admin.is_admin, admin.email = True, 'admin@example.test'
    db.commit()
    admin_id = admin.id
    assert login('bob').put(f"/api/v1/dives/{dives['alice-public']}/like", json={'liked': True}).status_code == 200
    db.query(DiveLike).update({DiveLike.created_at: datetime.utcnow() - timedelta(hours=2)})
    db.commit()
    sent = []
    monkeypatch.setattr(send_club_emails, 'SessionLocal', lambda: db)
    monkeypatch.setattr(send_club_emails.email_service, 'is_email_configured', lambda: True)
    monkeypatch.setattr(send_club_emails.email_service, 'send_message',
                        lambda message, to: sent.append((message['Subject'], to)) or (True, ''))
    settings = SimpleNamespace(app_public_url=APP, session_email_enabled=False)
    assert send_club_emails.preview(Namespace(preview_to=admin_id, limit=20, dry_run=False), settings) == 0
    assert sent == [('[Aperçu → alice] [Dive Analyser] Ton 101B a fait réagir bob', 'admin@example.test')]
    # Nothing logged, and the one-tap links lead nowhere: no token was kept.
    assert db.query(ClubEmailLog).count() == 0
    assert db.query(EmailActionToken).count() == 0
    # Only an administrator can receive previews.
    assert send_club_emails.preview(Namespace(preview_to=bob_id, limit=20, dry_run=False), settings) == 1
