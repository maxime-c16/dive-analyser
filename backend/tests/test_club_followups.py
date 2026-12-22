"""Follow-up club emails: who is due what, once, and what their links record."""
from datetime import datetime, timedelta

import pytest

from app.models.dive import Dive
from app.models.diver import Diver
from app.models.dive_social import ClubEmailLog, DiveLike, DiveReaction, SessionVote
from app.models.user_auth import AppUser
from app.services import club_followups, dive_reactions, test_accounts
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


# Monday 15 Dec 2026, 08:30 in Paris; the week told is 7 to 13 Dec.
MONDAY = datetime(2026, 12, 14, 7, 30)
IN_WEEK = datetime(2026, 12, 10, 18, 0)


def _alices_week(db, dives, users):
    """alice: two plongeons that week (one at a new height), one the week before, older history."""
    from app.models.dive import Dive
    alice_dive = db.get(Dive, dives['alice-public'])
    alice_dive.dive_datetime = IN_WEEK
    private = db.get(Dive, dives['alice-private'])
    private.dive_datetime = IN_WEEK + timedelta(hours=1)
    for when, code, height in ((datetime(2026, 10, 1, 18), '103B', '1m'), (datetime(2026, 12, 3, 18), '103B', '1m')):
        db.add(Dive(session_id=alice_dive.session_id, diver_id=alice_dive.diver_id, dive_code=code, height=height,
                    performance='G', performance_numeric=3, dive_datetime=when, visibility='public'))
    db.commit()
    return users['alice']


def _fan(db, name, email=None):
    fan = AppUser(email=email or f'{name}@example.test', display_name=name, role='friend')
    db.add(fan)
    db.flush()
    return fan


def test_week_email_goes_on_monday_once_with_one_line_per_person(workspace, pictures):
    from app.models.dive_social import DiveComment
    db, _login, dives, users, _ = workspace
    alice = _alices_week(db, dives, users)
    bob, fan = users['bob'], _fan(db, 'fan')
    tapped = IN_WEEK + timedelta(days=1)
    db.add_all([DiveLike(dive_id=dives['alice-public'], user_id=bob.id, created_at=tapped),
                DiveLike(dive_id=dives['alice-private'], user_id=bob.id, created_at=tapped),
                DiveReaction(dive_id=dives['alice-public'], user_id=bob.id, kind='propre', created_at=tapped),
                DiveComment(dive_id=dives['alice-public'], user_id=bob.id, body='Belle entrée', created_at=tapped),
                DiveReaction(dive_id=dives['alice-public'], user_id=fan.id, kind='propre', created_at=tapped),
                # Outside the week: not counted.
                DiveLike(dive_id=dives['alice-public'], user_id=fan.id, created_at=MONDAY + timedelta(minutes=5))])
    db.commit()
    assert alice.id in club_followups.recipients(db, MONDAY)
    assert club_followups.due_for(db, alice, MONDAY - timedelta(hours=1), APP) is None  # before 08:00 Paris

    due = club_followups.due_for(db, alice, MONDAY, APP)
    assert (due.kind, due.ref) == ('week', '2026-W50')
    assert due.message['Subject'] == '[Dive Analyser] Ta semaine : 2 plongeons, 1 première fois, 5 réactions'
    text = due.message.get_body(('plain',)).get_content()
    # One line per person, however many taps: bob first (4), then fan (1).
    assert 'bob : 3 réactions sur 2 plongeons · 1 commentaire' in text
    assert 'fan : 1 réaction\n' in text and text.count('bob :') == 1
    assert '101B à 3 m : premier plongeon à cette hauteur' in text
    assert 'Par rapport à la semaine d’avant : 2 plongeons (+1), 5 réactions (+5).' in text
    assert f'{APP}/dives' in text

    club_followups.log(db, alice.id, due.kind, due.ref, MONDAY)
    assert club_followups.due_for(db, alice, MONDAY + timedelta(days=1), APP) is None  # once a week


def test_week_email_needs_something_and_stops_after_wednesday(workspace, pictures):
    db, _login, dives, users, _ = workspace
    alice = _alices_week(db, dives, users)
    assert club_followups.due_for(db, alice, MONDAY + timedelta(days=3), APP) is None  # Thursday: too late
    assert club_followups.due_for(db, alice, MONDAY + timedelta(days=2), APP).kind == 'week'
    # carol has no plongeon and nobody looked at anything of hers.
    carol = _fan(db, 'carol')
    db.commit()
    assert club_followups.due_for(db, carol, MONDAY, APP) is None


def test_week_email_counts_dives_by_paris_week(workspace, pictures):
    """dive_datetime is naive UTC: Sunday 13 Dec 23:30 UTC is already Monday in Paris."""
    from app.models.dive import Dive
    db, _login, dives, users, _ = workspace
    alice = _alices_week(db, dives, users)
    ref = db.get(Dive, dives['alice-public'])
    db.add(Dive(session_id=ref.session_id, diver_id=ref.diver_id, dive_code='103B', height='1m', performance='G',
                performance_numeric=3, dive_datetime=datetime(2026, 12, 13, 23, 30), visibility='public'))
    db.commit()
    assert 'Ta semaine : 2 plongeons' in club_followups.due_for(db, alice, MONDAY, APP).message['Subject']


def test_the_e2e_test_account_never_reacts_in_an_email_nor_receives_one(workspace, pictures):
    db, _login, dives, users, _ = workspace
    alice = _alices_week(db, dives, users)
    robot = _fan(db, 'e2e-regression', 'e2e-regression@local')
    db.add_all([DiveReaction(dive_id=dives['alice-public'], user_id=robot.id, kind='propre', created_at=IN_WEEK),
                DiveLike(dive_id=dives['alice-public'], user_id=robot.id, created_at=IN_WEEK)])
    db.commit()
    due = club_followups.due_for(db, alice, MONDAY, APP)
    assert 'réaction' not in due.message['Subject'] and 'e2e-regression' not in _html(due)
    assert test_accounts.is_test_account(robot) and not test_accounts.is_test_account(users['bob'])
    assert club_followups.due_for(db, robot, MONDAY, APP) is None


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


def test_then_now_needs_a_better_plongeon_months_later(workspace, pictures, monkeypatch):
    db, _login, dives, users, session_id = workspace
    # About "then and now" only: the Monday week email must not depend on today's date.
    monkeypatch.setattr(club_followups, 'week_bounds', lambda now: None)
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
    # Two days on, the same comparison is not sent again. Another kind can be
    # due by then (the Monday weekly email when the test runs on a Saturday).
    again = club_followups.due_for(db, bob, now + timedelta(days=2), APP)
    assert again is None or again.kind != 'then_now'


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
    _alices_week(db, dives, users)
    assert login('bob').put(f"/api/v1/dives/{dives['alice-public']}/like", json={'liked': True}).status_code == 200
    db.query(DiveLike).update({DiveLike.created_at: IN_WEEK})
    db.commit()
    sent = []

    class Monday(datetime):
        @classmethod
        def utcnow(cls):
            return MONDAY
    monkeypatch.setattr(send_club_emails, 'datetime', Monday)
    monkeypatch.setattr(send_club_emails, 'SessionLocal', lambda: db)
    monkeypatch.setattr(send_club_emails.email_service, 'is_email_configured', lambda: True)
    monkeypatch.setattr(send_club_emails.email_service, 'send_message',
                        lambda message, to: sent.append((message['Subject'], to)) or (True, ''))
    settings = SimpleNamespace(app_public_url=APP, session_email_enabled=False)
    assert send_club_emails.preview(Namespace(preview_to=admin_id, limit=20, dry_run=False), settings) == 0
    assert sent == [('[Aperçu → alice] [Dive Analyser] Ta semaine : 2 plongeons, 1 première fois, 1 réaction',
                     'admin@example.test')]
    # Nothing logged, and the one-tap links lead nowhere: no token was kept.
    assert db.query(ClubEmailLog).count() == 0
    assert db.query(EmailActionToken).count() == 0
    # Only an administrator can receive previews.
    assert send_club_emails.preview(Namespace(preview_to=bob_id, limit=20, dry_run=False), settings) == 1


def test_week_email_tells_a_dive_once_and_counts_what_it_lists():
    from app.services import club_emails
    firsts = [{'id': 1, 'kind': 'first_success', 'dive_code': '402C', 'height': '3m'},
              {'id': 2, 'kind': 'first_dive', 'dive_code': '402C', 'height': '3m'},  # same dive, recorded earlier
              *({'id': 10 + i, 'kind': 'first_dive', 'dive_code': f'10{i}C', 'height': '3m'} for i in range(7))]
    message = club_emails.render_week_email(
        recipient_name='Sam', week_label='7 au 13 déc.', this={'dives': 30, 'firsts': 9, 'reactions': 0, 'views': 0,
                                                                'viewers': 0},
        before={'dives': 30, 'reactions': 0, 'views': 0}, best=[], firsts=firsts, people=[], people_total=0,
        week_url=APP, settings_url=APP, photos={})
    text = message.get_body(('plain',)).get_content()
    assert message['Subject'] == '[Dive Analyser] Ta semaine : 30 plongeons, 8 premières fois'
    assert '402C à 3 m : premier réussi.' in text and text.count('402C') == 1
    assert '7 premiers plongeons enregistrés : ' in text and 'et 1 autre.' in text
    assert '30 plongeons (=)' in text and 'réaction' not in text


def test_the_weekly_switch_sends_the_week_email_and_nothing_else(workspace, pictures, monkeypatch):
    from email.message import EmailMessage
    from types import SimpleNamespace

    db, _login, dives, users, _ = workspace
    alice = _alices_week(db, dives, users)

    def vote(db, user, now, app_url):  # a follow-up that would otherwise go first
        return club_followups.Due('vote', '1', EmailMessage())

    monkeypatch.setattr(club_followups, 'BUILDERS', (vote, club_followups.week))
    assert club_followups.due_for(db, alice, MONDAY, APP).kind == 'vote'
    weekly_only = club_followups.enabled_kinds(SimpleNamespace(session_email_enabled=False, weekly_email_enabled=True))
    assert weekly_only == ('week',)
    assert club_followups.due_for(db, alice, MONDAY, APP, weekly_only).kind == 'week'
    off = SimpleNamespace(session_email_enabled=False, weekly_email_enabled=False)
    assert club_followups.enabled_kinds(off) is None
    every = SimpleNamespace(session_email_enabled=True, weekly_email_enabled=False)
    assert club_followups.enabled_kinds(every) == ('vote', 'week')
