"""Worded reactions: scoped like the rest of the discussion, usable from an email link."""
from datetime import datetime, timedelta

from app.models.dive_social import DiveLike, DiveReaction, EmailActionToken
from app.models.notification import Notification
from app.services import dive_reactions
from tests.test_member_dive_visibility import workspace


def _notifications(db, user):
    db.expire_all()
    return db.query(Notification).filter_by(user_id=user.id, type='dive_reaction').all()


def test_reaction_is_idempotent_scoped_and_tells_the_owner_once(workspace):
    db, login, dives, users, _ = workspace
    url = f"/api/v1/dives/{dives['alice-public']}"
    bob = login('bob')
    for _ in range(2):
        response = bob.put(url + '/reactions/propre', json={'on': True})
        assert response.status_code == 200, response.text
        assert response.json()['reactions'] == {'propre': {'count': 1, 'mine': True}}
    assert bob.put(url + '/reactions/plat_espace', json={'on': True}).status_code == 200
    rows = _notifications(db, users['alice'])
    assert [(row.title, row.body) for row in rows] == [('bob a réagi à ton 101B', '✨ Propre')]

    # Catalog order, only what the plongeon has.
    assert bob.put(url + '/reactions/propre', json={'on': False}).json()['reactions'] == {'plat_espace': {'count': 1, 'mine': True}}
    assert bob.put(url + '/reactions/sparkle', json={'on': True}).status_code == 404
    assert bob.put(url + '/reactions/entry', json={'on': True}).status_code == 404  # an old kind is gone
    assert bob.put(f"/api/v1/dives/{dives['alice-private']}/reactions/propre", json={'on': True}).status_code == 404
    assert bob.put(f"/api/v1/dives/{dives['bob-public']}/reactions/propre", json={'on': True}).status_code == 409
    assert login('alice').get(url + '/social').json()['reactions'] == {'plat_espace': {'count': 1, 'mine': False}}


def test_social_shows_who_reacted_and_the_latest_words(workspace):
    db, login, dives, users, _ = workspace
    url = f"/api/v1/dives/{dives['alice-public']}"
    bob, viewer = login('bob'), None
    assert bob.put(url + '/reactions/trou', json={'on': True}).status_code == 200
    assert bob.put(url + '/reactions/hauteur', json={'on': True}).status_code == 200
    viewer = login('viewer')
    assert viewer.post(url + '/comments', json={'body': 'le soleil 🤩'}).status_code == 201
    response = viewer.put(url + '/reactions/trou', json={'on': True})
    assert response.status_code == 200, response.text
    recent = response.json()['recent']
    # One item per person, their latest: a busy member never hides the others.
    assert [(item['type'], item['name'], item.get('kind') or item.get('body')) for item in recent] == [
        ('reaction', 'viewer', 'trou'),
        ('reaction', 'bob', 'hauteur'),
    ]
    assert {'user_id', 'avatar_url', 'avatar_hud', 'at'} <= set(recent[0])
    assert response.json()['own'] is False
    assert login('alice').get(url + '/social').json()['own'] is True
    assert 'email' not in str(recent)

    people = login('alice').get(url + '/reactions').json()['people']
    assert [(person['name'], person['kinds']) for person in people] == [('viewer', ['trou']), ('bob', ['trou', 'hauteur'])]
    # A private plongeon's reactions stay as hidden as the plongeon.
    assert login('bob').get(f"/api/v1/dives/{dives['alice-private']}/reactions").status_code == 404


def test_a_like_tells_the_owner(workspace):
    db, login, dives, users, _ = workspace
    url = f"/api/v1/dives/{dives['alice-public']}/like"
    bob = login('bob')
    for _ in range(2):
        assert bob.put(url, json={'liked': True}).status_code == 200
    assert [row.body for row in _notifications(db, users['alice'])] == ['👏 Bravo']


def test_email_link_reacts_for_its_recipient_without_signing_in(workspace):
    db, login, dives, users, _ = workspace
    token = dive_reactions.mint_email_token(db, users['bob'].id)
    db.commit()
    client = login('bob')
    client.cookies.clear()

    def post(dive, kind='trou', raw=token):
        return client.post('/api/v1/email-actions/reaction', json={'token': raw, 'dive_id': dives[dive], 'kind': kind})

    response = post('alice-public')
    assert response.status_code == 200, response.text
    assert response.json() == {'kind': 'trou', 'label': '🕳️ Un trou', 'dive_code': '101B', 'diver_name': 'alice'}
    assert 'set-cookie' not in response.headers
    assert post('alice-public').status_code == 200  # a second tap changes nothing
    assert post('alice-public', kind='like').status_code == 200
    db.expire_all()
    assert db.query(DiveReaction).filter_by(user_id=users['bob'].id, source='email').count() == 1
    assert db.query(DiveLike).filter_by(user_id=users['bob'].id).count() == 1
    assert len(_notifications(db, users['alice'])) == 1

    assert post('alice-private').status_code == 404
    assert post('alice-public', kind='sparkle').status_code == 404
    assert post('alice-public', raw='nope').status_code == 404
    assert post('bob-public').status_code == 409
    assert client.get(f"/api/v1/dives/{dives['alice-public']}/social").status_code == 401

    db.query(EmailActionToken).update({'expires_at': datetime.utcnow() - timedelta(seconds=1)})
    db.commit()
    assert post('alice-public', kind='hauteur').status_code == 404


def test_session_email_shows_only_what_its_recipient_may_see(workspace):
    from datetime import date
    from app.models.dive import Dive
    from app.services import club_emails, session_email
    from app.services.dive_access import unscoped_reads

    db, _login, dives, users, _ = workspace
    with unscoped_reads(db):
        own = [db.get(Dive, dives['bob-public']), db.get(Dive, dives['bob-private'])]
    digest = session_email.build(db, users['bob'], [d.session_id for d in own])
    assert (digest.divers, digest.total) == (2, 4)
    assert [(o.dive.id, o.diver_name) for o in digest.others] == [(dives['alice-public'], 'alice')]
    assert digest.moment.dive.id == dives['alice-public']
    assert digest.moment_headline == 'alice a passé son premier 101B.'

    msg = club_emails.render_session_email(
        recipient_name='bob', diver_name='bob', depositor_name='Max',
        session_label=session_email.sessions_label([date(2026, 12, 12)]), session_day=12,
        divers=digest.divers, total=digest.total,
        own=[{'id': d.id, 'dive_code': d.dive_code, 'height': d.height} for d in own], own_total=2,
        others=[{'id': o.dive.id, 'dive_code': o.dive.dive_code, 'height': o.dive.height, 'diver_name': o.diver_name}
                for o in digest.others],
        moment={'id': digest.moment.dive.id, 'dive_code': '101B', 'height': '3m', 'diver_name': 'alice',
                'headline': digest.moment_headline, 'kind': digest.moment_kind},
        claim_url='https://app.test/claim#t=C', react_url='https://app.test/react#t=R',
        settings_url='https://app.test/account', photos={},
    )
    body = msg.get_body(('html',)).get_content()
    assert msg['Subject'] == '[Dive Analyser] 2 plongeons en ligne (samedi 12 décembre)'
    assert '2 plongeons dans la boîte.' in body and 'alice a passé son premier 101B.' in body
    assert 'cid:art-moment' in body  # drawn without a photo; the hero too
    assert f"https://app.test/react#t=R&amp;d={dives['alice-public']}&amp;k=unlocked" in body
    assert str(dives['alice-private']) not in {part.split('&')[0] for part in body.split('d=')[1:]}


def _deliver(db, dives, name, **values):
    """Turn a fixture dive into a triage delivery its owner has not opened."""
    from app.models.dive import Dive
    from app.services.dive_access import unscoped_reads

    with unscoped_reads(db):
        dive = db.get(Dive, dives[name])
        state = dict(visibility='private', batch_id='b1', accepted_at=None, share_on_accept=True, club_members_only=True)
        for key, value in {**state, **values}.items():
            setattr(dive, key, value)
        db.commit()
        db.expunge_all()


def test_a_private_plongeon_stays_private_even_for_session_mates(workspace):
    from app.models.dive import Dive
    from app.services.dive_access import unscoped_reads
    from app.services.user_access import can_user_access_video

    db, login, dives, users, _ = workspace
    _deliver(db, dives, 'alice-private')
    url = f"/api/v1/dives/{dives['alice-private']}/social"
    # Bob dived in the same session; a private plongeon is still Alice's alone.
    assert login('bob').get(url).status_code == 404
    with unscoped_reads(db):
        video = db.get(Dive, dives['alice-private']).video_uuid
    assert can_user_access_video(db, users['bob'], video).allowed is False
    assert login('bob').put(f"/api/v1/dives/{dives['alice-private']}/reactions/propre", json={'on': True}).status_code == 404
    # Her public one is open to every member.
    assert login('viewer').get(f"/api/v1/dives/{dives['alice-public']}/social").status_code == 200


def _photo(colour):
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', (90, 160), colour).save(out, 'JPEG')
    return out.getvalue()


def _pictures(msg):
    """The generated pictures (buttons and pills, drawn too, are left out)."""
    return {part['Content-ID'].strip('<>'): part.get_payload(decode=True)
            for part in msg.walk() if part.get_content_maintype() == 'image' and part['Content-ID'].strip('<>').startswith('art-')}


def test_club_emails_draw_their_pictures_and_survive_without(monkeypatch):
    import io
    from PIL import Image
    from app.services import club_emails, email_art

    photos = {1: _photo('navy'), 11: _photo('teal'), 12: _photo('gray')}
    lea = {'id': 11, 'dive_code': '5134D', 'height': '3m', 'diver_name': 'Léa'}
    tom = {'id': 12, 'dive_code': '105B', 'height': '3m', 'diver_name': 'Tom'}
    urls = dict(settings_url='https://app.test/account')
    react = 'https://app.test/react#t=R'

    def session(**extra):
        return club_emails.render_session_email(
            recipient_name='Sam', diver_name='Sam', depositor_name='Max', session_label='samedi 12 décembre',
            session_day=12, divers=3, total=9,
            own=[{'id': 1, 'dive_code': '105B', 'height': '3m', 'performance': 'G'}], own_total=1, others=[lea, tom],
            moment={**lea, 'headline': 'Léa a passé son premier 5134D.', 'kind': 'first'},
            claim_url='https://app.test/claim#t=C', react_url=react, **urls, **extra)

    msg = session(photos=photos)
    pictures = _pictures(msg)
    assert sorted(pictures) == ['art-hero', 'art-moment', 'art-others']
    assert all(Image.open(io.BytesIO(data)).size[0] == 1120 for data in pictures.values())
    body = msg.get_body(('html',)).get_content()
    assert 'alt="Séance du samedi 12 décembre : 1 plongeon dans la boîte. 3 plongeurs, 9 plongeons en tout, dont 1 à toi."' in body
    assert f'{react}&amp;d=12&amp;k=like' in body  # a bravo for each of the others
    assert 'alt="Voir les vidéos"' in body and 'alt="👏 Tom"' in body and 'alt="🔓 Unlocked"' in body  # buttons and pills are pictures
    assert 'background-image:linear-gradient(#0c1012,#0c1012)' in body  # the ground survives dark-mode recolouring
    assert '1 plongeon dans la boîte.' in msg.get_body(('plain',)).get_content()

    # No photo of the others: that picture is skipped, its words remain.
    msg = session(photos={1: photos[1]})
    assert sorted(_pictures(msg)) == ['art-hero', 'art-moment']
    assert 'Aussi au bassin : Tom' in msg.get_body(('html',)).get_content()

    others = [
        club_emails.render_week_email(
            recipient_name='Sam', week_label='7 au 13 déc.',
            this={'dives': 3, 'firsts': 1, 'reactions': 2, 'views': 9, 'viewers': 4},
            before={'dives': 0, 'reactions': 0, 'views': 0}, best=[{'id': 1, 'dive_code': '105B', 'performance': 'G'}],
            firsts=[{'id': 1, 'kind': 'first_perfect', 'dive_code': '105B', 'height': '3m'}],
            people=[('Léa', '1 réaction'), ('Tom', '1 commentaire')], people_total=2,
            week_url='https://app.test/d', photos=photos, **urls),
        club_emails.render_vote_email(
            recipient_name='Sam', session_label='samedi 12 décembre', candidates=[lea, tom], vote_url=react,
            session_url='https://app.test/s', photos=photos, **urls),
        club_emails.render_result_email(
            recipient_name='Sam', session_label='samedi 12 décembre', winner={**lea, 'votes': 4}, is_winner=False,
            dive_url='https://app.test/d', react_url=react, photos=photos, **urls),
        club_emails.render_then_now_email(
            recipient_name='Sam', dive_code='105B', gap_label='3 mois', then={'id': 12, 'when': 'sept.', 'word': 'Moyen'},
            now={'id': 1, 'when': 'déc.', 'word': 'Bon'}, compare_url='https://app.test/c', photos=photos, **urls),
        club_emails.render_next_session_email(
            recipient_name='Sam', day_label='sam. 19 déc.', place_label='10 h', going=['Léa', 'Tom'], last_dive=None,
            yes_url='https://app.test/y', no_url='https://app.test/n', calendar_url='https://app.test/cal',
            photos=photos, **urls),
    ]
    assert [msg['Subject'] for msg in others] == [
        '[Dive Analyser] Ta semaine : 3 plongeons, 1 première fois, 2 réactions',
        '[Dive Analyser] Plongeon du jour : tu votes pour qui ? (samedi 12 décembre)',
        '[Dive Analyser] Léa rafle le plongeon du jour (5134D, 4 voix)',
        '[Dive Analyser] Regarde ton 105B, 3 mois après',
        '[Dive Analyser] Séance sam. 19 déc., tu viens ?',
    ]
    assert all('art-hero' in _pictures(msg) for msg in others)

    # The drawing breaks: every email still says what it has to say.
    monkeypatch.setattr(email_art, '_backdrop', lambda *args, **kwargs: 1 / 0)
    msg = session(photos=photos)
    assert _pictures(msg) == {}
    assert 'Léa a passé son premier 5134D.' in msg.get_body(('html',)).get_content()


def test_reaction_catalog_is_shared_and_every_emoji_can_be_drawn():
    import json
    import pathlib
    from app.services import email_art, reaction_catalog

    root = pathlib.Path(__file__).resolve().parent.parent
    backend = json.loads((root / 'app' / 'assets' / 'reactions.json').read_text(encoding='utf-8'))
    frontend_copy = root.parent / 'frontend' / 'src' / 'components' / 'clip-viewer' / 'reactions.json'
    if frontend_copy.exists():  # the backend image ships without the frontend
        assert json.loads(frontend_copy.read_text(encoding='utf-8')) == backend
    assert len(reaction_catalog.KINDS) == len(set(reaction_catalog.KINDS)) == 48
    assert all(len(kind) <= 16 for kind in reaction_catalog.KINDS)  # email link payload limit
    for kind in (*reaction_catalog.KINDS, None):
        label = reaction_catalog.label(kind) if kind else '👏 Bravo'
        picture, words = email_art.split_emoji(label)
        assert picture is not None and words, label


def test_two_guests_with_the_same_name_stay_two_people(workspace):
    from app.models.dive_share import DiveGuest
    from app.models.dive_social import DiveComment
    db, login, dives, users, _ = workspace
    guests = [DiveGuest(token_hash=f'same-name-{n}', display_name='Camille') for n in range(2)]
    db.add_all(guests)
    db.flush()
    for n, guest in enumerate(guests):
        db.add(DiveComment(dive_id=dives['alice-public'], guest_id=guest.id, body=f'bravo {n}',
                           created_at=datetime.now() - timedelta(minutes=n)))
    db.commit()
    recent = dive_reactions.recent(db, dives['alice-public'])
    assert [(item['name'], item['body']) for item in recent] == [('Camille', 'bravo 0'), ('Camille', 'bravo 1')]
    assert 'guest_id' not in str(recent)


def test_a_busy_member_never_hides_the_others(workspace):
    from app.models.dive_social import DiveComment
    db, login, dives, users, _ = workspace
    dive_id = dives['alice-public']
    start = datetime.now() - timedelta(hours=3)
    db.add(DiveComment(dive_id=dive_id, user_id=users['viewer'].id, body='première', created_at=start))
    db.add(DiveReaction(dive_id=dive_id, user_id=users['alice'].id, kind='propre', created_at=start - timedelta(minutes=1)))
    # Sixty newer comments by one member, more than any per-source page.
    db.add_all(DiveComment(dive_id=dive_id, user_id=users['bob'].id, body=f'encore {n}',
                           created_at=start + timedelta(minutes=n + 1)) for n in range(60))
    db.add_all(DiveReaction(dive_id=dive_id, user_id=users['bob'].id, kind=kind,
                            created_at=start + timedelta(minutes=n + 1))
               for n, kind in enumerate(dive_reactions.REACTION_KINDS))
    db.commit()
    recent = dive_reactions.recent(db, dive_id)
    assert [item['name'] for item in recent] == ['bob', 'viewer', 'alice']
    assert recent[0]['body'] == 'encore 59'
    people = dive_reactions.people(db, dive_id)
    assert [person['name'] for person in people] == ['bob', 'alice']
    assert people[0]['kinds'] == list(dive_reactions.REACTION_KINDS)
