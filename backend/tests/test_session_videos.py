"""Shared sessions: B2 inbox ingestion, member playback and guest links."""
import hashlib
import hmac
import json
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.main import app
from app.models.notification import Notification
from app.models.session import Session as TrainingSession
from app.models.session_video import SessionVideo, SessionVideoPlaybackIssue, SessionVideoShare
from app.services import session_videos as service
from app.services import telegram
from tests.test_member_dive_visibility import workspace

SECRET = 'test-event-secret'
KEY = 'inbox/IMG_2651.MOV'
# Shape of the real iPhone 17 probe (trimmed), including the GPS tag that
# must never be stored or returned.
PROBE = {
    'format': {
        'duration': '1936.801667', 'size': '3338404955', 'bit_rate': '13789351',
        'tags': {'creation_time': '2026-10-17T11:05:10.000000Z',
                 'com.apple.quicktime.location.ISO6709': '+48.8561+002.4341+080.134/',
                 'com.apple.quicktime.creationdate': '2026-10-17T13:05:10+0200'},
    },
    'streams': [
        {'codec_type': 'video', 'codec_name': 'hevc', 'codec_tag_string': 'hvc1', 'profile': 'Main 10',
         'level': 123, 'pix_fmt': 'yuv420p10le', 'color_transfer': 'arib-std-b67', 'width': 1920,
         'height': 1080, 'r_frame_rate': '60/1', 'avg_frame_rate': '69691800/1162081'},
        {'codec_type': 'audio', 'codec_name': 'aac', 'profile': 'LC'},
        {'codec_type': 'audio', 'codec_tag_string': 'apac'},
        {'codec_type': 'data', 'codec_tag_string': 'mebx'},
    ],
}


class FakeB2:
    def __init__(self):
        self.objects = {'inbox/': 0, KEY: 3338404955, 'inbox/notes.txt': 4}
        self.presigned = []
        self.page_size = 1000

    def head_object(self, Bucket, Key):
        return {'ContentLength': self.objects[Key], 'ETag': '"abc-637"',
                'LastModified': datetime(2026, 10, 28, 13, 50, tzinfo=timezone.utc)}

    def list_objects_v2(self, Bucket, Prefix, MaxKeys, ContinuationToken=None, StartAfter=None):
        ordered = sorted(k for k in self.objects if k.startswith(Prefix) and (StartAfter is None or k > StartAfter))
        start = int(ContinuationToken) if ContinuationToken else 0
        limit = min(MaxKeys, self.page_size)
        page = ordered[start:start + limit]
        return {'Contents': [{'Key': k, 'Size': self.objects[k], 'LastModified': datetime(2026, 10, 28, tzinfo=timezone.utc)}
                             for k in page], 'IsTruncated': start + limit < len(ordered),
                'NextContinuationToken': str(start + limit) if start + limit < len(ordered) else None}

    def generate_presigned_url(self, operation, Params, ExpiresIn):
        self.presigned.append((Params, ExpiresIn))
        return f"https://b2.example.test/{Params['Bucket']}/{Params['Key']}?sig=x"


@pytest.fixture
def sessions_env(workspace, monkeypatch):
    db, login, dives, users, training_id = workspace
    settings = get_settings()
    for name, value in dict(shared_sessions_enabled=True, shared_sessions_owner_email='alice@example.test',
                            sessions_b2_event_secret=SECRET, app_public_url='https://dive.example.test',
                            sessions_telegram_bot_token='', sessions_telegram_chat_id='').items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr('app.services.session_images.extract_images', lambda video: None)
    b2 = FakeB2()
    probes = []
    monkeypatch.setattr(service, 'storage_client', lambda: b2)
    monkeypatch.setattr(service, 'run_ffprobe', lambda url: probes.append(url) or json.loads(json.dumps(PROBE)))
    shared = db

    class Borrowed:
        """Background ingestion borrows the test session (StaticPool sqlite)."""
        def __getattr__(self, name):
            return getattr(shared, name)

        def close(self):
            pass
    monkeypatch.setattr('app.database.SessionLocal', lambda: Borrowed())
    return db, login, users, b2, probes


def signed(body: bytes) -> dict:
    return {'X-Bz-Event-Notification-Signature': 'v1=' + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest(),
            'Content-Type': 'application/json'}


def event_body(*events) -> bytes:
    return json.dumps({'events': list(events)}).encode()


def created(key=KEY, kind='b2:ObjectCreated:MultipartUpload', bucket='diveanalyzer-sessions'):
    return {'eventType': kind, 'bucketName': bucket, 'objectName': key, 'objectSize': 3338404955,
            'eventTimestamp': 1761659422601, 'eventId': 'e1'}


def test_probe_parsing_matches_real_iphone_shape():
    result = service.parse_probe(PROBE)
    assert result.codec_string == 'hvc1.2.4.L123.B0'
    assert result.audio_codec_string == 'mp4a.40.2'
    assert result.color_transfer == 'arib-std-b67'
    assert (result.width, result.height, round(result.fps)) == (1920, 1080, 60)
    utc, day = service.local_day(result.recorded_at, datetime.now(timezone.utc))
    assert utc == datetime(2026, 10, 17, 11, 5, 10) and day == date(2026, 10, 17)
    # Late-evening UTC recordings belong to the next Paris day.
    _, late = service.local_day(datetime(2026, 7, 1, 22, 30, tzinfo=timezone.utc), datetime.now(timezone.utc))
    assert late == date(2026, 7, 2)
    assert service.codec_string({'codec_name': 'h264', 'profile': 'High', 'level': 40}) == 'avc1.640028'


def test_feature_off_hides_every_route(sessions_env, monkeypatch):
    db, login, *_ = sessions_env
    monkeypatch.setattr(get_settings(), 'shared_sessions_enabled', False)
    body = event_body(created())
    assert login('alice').get('/api/v1/session-videos').status_code == 404
    assert login('alice').post('/api/v1/session-videos/b2-events', content=body, headers=signed(body)).status_code == 404
    assert login('alice').get('/api/v1/auth/me').json()['features']['shared_sessions'] is False
    assert service.start_reconciler() is None


def test_event_signature_is_required_and_duplicates_ingest_once(sessions_env):
    db, login, users, b2, probes = sessions_env
    client = login('viewer')
    client.cookies.clear()  # Backblaze has no session
    body = event_body(created())
    assert client.post('/api/v1/session-videos/b2-events', content=body).status_code == 401
    assert client.post('/api/v1/session-videos/b2-events', content=body,
                       headers={**signed(body), 'X-Bz-Event-Notification-Signature': 'v1=' + '0' * 64}).status_code == 401
    tampered = body.replace(b'IMG_2651', b'IMG_2652')
    assert client.post('/api/v1/session-videos/b2-events', content=tampered, headers=signed(body)).status_code == 401
    for _ in range(3):  # at-least-once delivery
        response = client.post('/api/v1/session-videos/b2-events', content=body, headers=signed(body))
        assert response.status_code == 200 and response.json() == {'accepted': 1}
    video = db.query(SessionVideo).one()
    assert video.status == 'ready' and len(probes) == 1
    assert video.recorded_date == date(2026, 10, 17) and video.size_bytes == 3338404955
    session = db.get(TrainingSession, video.session_id)
    assert session.date == date(2026, 10, 17)
    notes = db.query(Notification).filter_by(type='session_video').all()
    assert len(notes) == 1 and notes[0].user_id == users['alice'].id
    assert '17/10/2026' in notes[0].body and '32 min' in notes[0].body
    # Probe URL: short-lived presigned GET, never a copy.
    assert b2.presigned[0][1] == service.PROBE_URL_TTL_SECONDS


def test_events_outside_the_inbox_or_bucket_are_ignored(sessions_env):
    db, login, *_ = sessions_env
    body = event_body({'eventType': 'b2:TestEvent'}, created('lab/x.mov'), created('inbox/notes.txt'),
                      created(bucket='other-bucket'), created(kind='b2:ObjectDeleted:Delete'))
    client = login('viewer')
    client.cookies.clear()
    response = client.post('/api/v1/session-videos/b2-events', content=body, headers=signed(body))
    assert response.json() == {'accepted': 0}
    assert db.query(SessionVideo).count() == 0
    assert login('viewer').post('/api/v1/session-videos/b2-events', content=b'nope',
                                headers=signed(b'nope')).status_code == 400


def test_reconciliation_rotates_past_the_key_budget(sessions_env, monkeypatch):
    service._reconcile_start_after = None
    monkeypatch.setattr(service, 'RECONCILE_MAX_KEYS', 2)
    monkeypatch.setattr(service, 'RECONCILE_MAX_INGESTS', 10)
    db, login, users, b2, probes = sessions_env
    b2.objects = {f'inbox/{name}.MOV': 100 for name in ('a', 'b', 'c')}
    b2.page_size = 2
    try:
        assert service.reconcile(db) == 2
        assert service.reconcile(db) == 1
        assert service.reconcile(db) == 0
        assert db.query(SessionVideo).count() == 3
    finally:
        service._reconcile_start_after = None


def test_reconciliation_ingests_missed_objects_once_and_reuses_the_day(sessions_env):
    db, login, users, b2, probes = sessions_env
    existing = TrainingSession(date=date(2026, 10, 17), notes='coach day')
    db.add(existing)
    db.commit()
    assert service.reconcile(db) == 1
    assert service.reconcile(db) == 0
    video = db.query(SessionVideo).one()
    assert video.session_id == existing.id and len(probes) == 1
    assert db.query(TrainingSession).filter_by(date=date(2026, 10, 17)).count() == 1
    assert db.query(Notification).filter_by(type='session_video').count() == 1


def test_probe_failure_is_retried_without_notifying(sessions_env, monkeypatch):
    db, login, users, b2, probes = sessions_env

    def broken(url):
        raise RuntimeError('ffprobe exited 1')
    monkeypatch.setattr(service, 'run_ffprobe', broken)
    row = service.ingest_object(db, KEY)
    assert row.status == 'failed' and row.attempts == 1 and row.last_error == 'ffprobe exited 1'
    assert db.query(Notification).count() == 0
    monkeypatch.setattr(service, 'run_ffprobe', lambda url: PROBE)
    assert service.reconcile(db) == 1
    row = db.query(SessionVideo).one()
    assert row.status == 'ready' and row.attempts == 2 and row.last_error is None


def test_missing_owner_skips_ingestion(sessions_env, monkeypatch):
    db, *_ = sessions_env
    monkeypatch.setattr(get_settings(), 'shared_sessions_owner_email', 'nobody@example.test')
    assert service.ingest_object(db, KEY) is None
    assert db.query(SessionVideo).count() == 0


def test_members_watch_and_only_the_owner_shares(sessions_env):
    db, login, users, b2, _ = sessions_env
    video_id = service.ingest_object(db, KEY).id
    viewer = login('viewer')
    listing = viewer.get('/api/v1/session-videos').json()
    assert [item['id'] for item in listing['items']] == [video_id]
    detail = viewer.get(f'/api/v1/session-videos/{video_id}').json()
    assert detail['can_share'] is False and detail['codec_string'] == 'hvc1.2.4.L123.B0'
    assert 'ISO6709' not in json.dumps(detail) and 'object_key' not in detail and 'bucket' not in detail
    play = viewer.get(f'/api/v1/session-videos/{video_id}/play', follow_redirects=False)
    assert play.status_code == 302 and play.headers['location'].startswith('https://b2.example.test/')
    assert play.headers['cache-control'] == 'private, no-store'
    params, ttl = b2.presigned[-1]
    assert params['ResponseContentType'] == 'video/mp4' and ttl == get_settings().sessions_playback_ttl_seconds
    viewer.get(f'/api/v1/session-videos/{video_id}/download', follow_redirects=False)
    assert b2.presigned[-1][0]['ResponseContentDisposition'] == 'attachment; filename="IMG_2651.MOV"'
    assert viewer.post(f'/api/v1/session-videos/{video_id}/shares').status_code == 403
    assert login('alice').get(f'/api/v1/session-videos/{video_id}').json()['can_share'] is True
    viewer.cookies.clear()
    assert viewer.get(f'/api/v1/session-videos/{video_id}/play').status_code == 401


def test_guest_link_capability_identity_and_revocation(sessions_env):
    db, login, users, b2, _ = sessions_env
    video_id = service.ingest_object(db, KEY).id
    owner = login('alice')
    path = owner.post(f'/api/v1/session-videos/{video_id}/shares').json()['path']
    share_path, token = urlsplit(path).path, urlsplit(path).fragment
    assert share_path.startswith('/share/session/') and len(token) == 43
    assert token not in db.query(SessionVideoShare).one().token_hash
    base = '/api/v1/shared-dives/sessions/' + share_path.rsplit('/', 1)[-1]
    with TestClient(app, base_url='https://testserver') as guest:
        assert guest.get(base + '/video').status_code == 404
        assert guest.post(base + '/visit', headers={'X-Dive-Share': 'x' * 43}).status_code == 404
        identity = guest.post(base + '/visit', headers={'X-Dive-Share': token}).json()
        from app.api.v1.dive_sharing import CHARACTERS
        assert identity['guest_name'] in CHARACTERS and identity['id'] == video_id
        assert guest.post(base + '/visit', headers={'X-Dive-Share': token}).json()['guest_id'] == identity['guest_id']
        cookie = next(c for c in guest.cookies.jar if c.name == 'dive_guest')
        assert cookie.path == '/api/v1/shared-dives'  # same identity as dive links
        response = guest.get(identity['video_url'], follow_redirects=False)
        assert response.status_code == 302 and response.headers['referrer-policy'] == 'no-referrer'
        assert identity['download_url'] == ''
        assert guest.get(base + '/download', follow_redirects=False).status_code == 401
        for _ in range(2):
            assert guest.post(base + '/playback-issues', json={'reason': 'no_frames'}).status_code == 204
        assert guest.post(base + '/playback-issues', json={'reason': 'bogus'}).status_code == 422
        issues = db.query(SessionVideoPlaybackIssue).all()
        assert len(issues) == 1 and issues[0].viewer_guest_id == identity['guest_id']
        for path in ('/api/v1/session-videos', f'/api/v1/session-videos/{video_id}/play', '/api/v1/auth/me'):
            assert guest.get(path).status_code == 401
        assert owner.get(f'/api/v1/session-videos/{video_id}/shares').json() == {'active_count': 1}
        assert owner.delete(f'/api/v1/session-videos/{video_id}/shares').status_code == 204
        assert guest.get(identity['video_url'], follow_redirects=False).status_code == 404
        assert guest.post(base + '/visit', headers={'X-Dive-Share': token}).status_code == 404


def test_member_playback_issue_is_counted_once_per_hour(sessions_env):
    db, login, *_ = sessions_env
    video_id = service.ingest_object(db, KEY).id
    client = login('viewer')
    for _ in range(3):
        assert client.post(f'/api/v1/session-videos/{video_id}/playback-issues',
                           json={'reason': 'unsupported'}).status_code == 204
    assert client.post(f'/api/v1/session-videos/{video_id}/playback-issues',
                       json={'reason': 'unsupported'}, headers={'Origin': 'https://evil.test'}).status_code == 403
    assert db.query(SessionVideoPlaybackIssue).count() == 1


def test_telegram_message_carries_a_working_guest_link_once(sessions_env, monkeypatch):
    db, login, users, b2, _ = sessions_env
    settings = get_settings()
    monkeypatch.setattr(settings, 'sessions_telegram_bot_token', 'bot-token')
    monkeypatch.setattr(settings, 'sessions_telegram_chat_id', '42')
    sent = []
    monkeypatch.setattr(telegram, 'send', lambda text: sent.append(text) or True)
    video_id = service.ingest_object(db, KEY).id
    service.ingest_object(db, KEY)
    assert len(sent) == 1 and db.query(SessionVideoShare).count() == 1
    link = next(line for line in sent[0].splitlines() if 'invité' in line).split(' : ', 1)[1]
    assert link.startswith('https://dive.example.test/share/session/')
    share_id, token = urlsplit(link).path.rsplit('/', 1)[-1], urlsplit(link).fragment
    with TestClient(app, base_url='https://testserver') as guest:
        visit = guest.post(f'/api/v1/shared-dives/sessions/{share_id}/visit', headers={'X-Dive-Share': token})
        assert visit.status_code == 200 and visit.json()['id'] == video_id
    assert f'/sessions/shared/{db.get(SessionVideo, video_id).session_id}' in sent[0]


def test_telegram_never_leaks_the_token_in_logs(monkeypatch, caplog):
    import requests
    settings = get_settings()
    monkeypatch.setattr(settings, 'sessions_telegram_bot_token', 'SECRET-BOT-TOKEN')
    monkeypatch.setattr(settings, 'sessions_telegram_chat_id', '42')

    def boom(url, **kwargs):
        raise requests.ConnectionError(f'cannot reach {url}')
    monkeypatch.setattr(requests, 'post', boom)
    assert telegram.send('hello') is False
    assert 'SECRET-BOT-TOKEN' not in caplog.text


@pytest.mark.parametrize("status", [206, 403, 200, 302])
def test_prepare_session_download_checks_the_exact_bounded_attachment(sessions_env, monkeypatch, status):
    import requests

    db, login, _, b2, _ = sessions_env
    video_id = service.ingest_object(db, KEY).id
    endpoint = f'/api/v1/session-videos/{video_id}/download/prepare'
    checked = []
    closed = []

    class Probe:
        status_code = status
        headers = {'Content-Length': '1', 'Content-Range': 'bytes 0-0/500'}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            closed.append(True)

    def get(url, **options):
        checked.append(url)
        assert options == {
            'headers': {'Range': 'bytes=0-0'},
            'stream': True,
            'timeout': (3, 4),
            'allow_redirects': False,
        }
        return Probe()

    monkeypatch.setattr(requests, 'get', get)
    viewer = login('viewer')
    count = len(b2.presigned)
    response = viewer.get(endpoint)
    assert len(b2.presigned) == count + 1
    assert closed == [True]
    if status == 206:
        assert response.status_code == 200
        assert response.json()['url'] == checked[0]
        assert response.headers['cache-control'] == 'private, no-store'
        assert b2.presigned[-1][0]['ResponseContentDisposition'].startswith('attachment;')
    else:
        assert response.status_code == 503
        assert checked[0] not in response.text

    viewer.cookies.clear()
    assert viewer.get(endpoint).status_code == 401
    assert len(checked) == 1


def test_prepare_session_download_reports_saturation(sessions_env):
    db, login, _, b2, _ = sessions_env
    video_id = service.ingest_object(db, KEY).id
    endpoint = f'/api/v1/session-videos/{video_id}/download/prepare'
    viewer = login('viewer')
    before = len(b2.presigned)
    slots = service._download_checks
    for _ in range(4):
        assert slots.acquire(blocking=False)
    try:
        response = viewer.get(endpoint)
        assert response.status_code == 429
        assert response.headers['retry-after'] == '2'
        assert response.headers['cache-control'] == 'private, no-store'
        assert len(b2.presigned) == before
    finally:
        for _ in range(4):
            slots.release()


def test_ingest_auto_queues_detection_when_enabled_and_stays_idempotent(sessions_env, monkeypatch):
    from app.models.session_clip_triage import SessionDetectionJob
    from app.services import session_detection

    db, _, _, b2, _ = sessions_env
    settings = get_settings()
    for extra in ('inbox/disabled.mov', 'inbox/manual.mov', 'inbox/resilient.mov'):
        b2.objects[extra] = 3338404955

    # Detection disabled -> no job auto-queued
    monkeypatch.setattr(settings, 'session_detection_enabled', False)
    monkeypatch.setattr(settings, 'session_detection_auto_start', True)
    v_off = service.ingest_object(db, 'inbox/disabled.mov')
    assert v_off is not None and v_off.status == 'ready'
    assert db.get(SessionDetectionJob, v_off.id) is None

    # Detection enabled, auto_start disabled -> no job auto-queued
    monkeypatch.setattr(settings, 'session_detection_enabled', True)
    monkeypatch.setattr(settings, 'session_detection_auto_start', False)
    v_manual = service.ingest_object(db, 'inbox/manual.mov')
    assert v_manual is not None and v_manual.status == 'ready'
    assert db.get(SessionDetectionJob, v_manual.id) is None

    # Both enabled -> newly ingested video is automatically queued for detection
    monkeypatch.setattr(settings, 'session_detection_auto_start', True)
    video = service.ingest_object(db, KEY)
    job = db.get(SessionDetectionJob, video.id)
    assert job is not None
    assert job.status == 'queued'
    assert job.source_etag == video.etag
    assert job.requested_by == video.owner_user_id

    # Marking the job failed and re-running auto_queue / ingest must never loop-retry
    job.status = 'failed'
    db.commit()
    assert session_detection.auto_queue(db, video.id) is None
    assert db.get(SessionDetectionJob, video.id).status == 'failed'

    def failed_enqueue(db, video):
        raise RuntimeError('queue unavailable')

    # Failure inside the actual initial enqueue path must never break ingestion.
    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', failed_enqueue)
    v_resilient = service.ingest_object(db, 'inbox/resilient.mov')
    assert v_resilient is not None and v_resilient.status == 'ready'
    assert db.get(SessionDetectionJob, v_resilient.id) is None


def test_transient_enqueue_failure_marks_retry_and_recovers_without_reprobe(sessions_env, monkeypatch):
    """Copilot r4768276493: a transient auto-enqueue failure must not strand a ready video."""
    from app.models.session_clip_triage import SessionDetectionJob
    from app.services import session_detection

    db, _, users, b2, probes = sessions_env
    b2.objects['inbox/retry.mov'] = 100
    settings = get_settings()
    monkeypatch.setattr(settings, 'session_detection_enabled', True)
    monkeypatch.setattr(settings, 'session_detection_auto_start', True)

    real_enqueue = session_detection.enqueue_in_transaction

    def flaky_enqueue(db, video):
        raise RuntimeError('queue unavailable')

    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', flaky_enqueue)
    video = service.ingest_object(db, 'inbox/retry.mov')
    video_id = video.id
    assert video.status == 'ready'
    db.expire_all()
    assert db.get(SessionVideo, video_id).detection_retry_at is not None
    assert db.get(SessionDetectionJob, video_id) is None
    assert len(probes) == 1
    # The arrival went out once; the triage-ready alert is held while retryable.
    assert db.query(Notification).filter_by(type='session_video').count() == 1
    assert db.query(Notification).filter_by(type='session_detection').count() == 0

    # A duplicate B2 delivery neither re-probes nor replays the arrival.
    again = service.ingest_object(db, 'inbox/retry.mov')
    assert again.id == video_id and len(probes) == 1
    db.expire_all()
    assert db.get(SessionVideo, video_id).detection_retry_at is not None
    assert db.query(Notification).filter_by(type='session_video').count() == 1
    assert db.query(Notification).filter_by(type='session_detection').count() == 0

    # Recovery needs no new event and no re-probe.
    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', real_enqueue)
    assert session_detection.retry_pending_auto_starts(db) == 1
    job = db.get(SessionDetectionJob, video_id)
    assert job is not None and job.status == 'queued' and job.source_etag == video.etag
    db.expire_all()
    assert db.get(SessionVideo, video_id).detection_retry_at is None
    assert len(probes) == 1
    assert session_detection.retry_pending_auto_starts(db) == 0

    # The scan still settles and notifies exactly once.
    leased = session_detection.lease(db, 'mac-media-01')
    assert leased['video_id'] == video_id
    session_detection.complete(db, video_id, 'mac-media-01', leased['lease_token'], 'test', [(10.0, 9.5)])
    assert db.query(Notification).filter_by(type='session_detection').count() == 1
    assert db.query(Notification).filter_by(type='session_video').count() == 1


def test_enqueue_retry_backoff_avoids_starvation_and_respects_auto_start(sessions_env, monkeypatch):
    from app.models.session_clip_triage import SessionDetectionJob
    from app.services import session_detection

    db, _, users, b2, probes = sessions_env
    b2.objects['inbox/poison.mov'] = 100
    b2.objects['inbox/healthy.mov'] = 100
    settings = get_settings()
    monkeypatch.setattr(settings, 'session_detection_enabled', True)
    monkeypatch.setattr(settings, 'session_detection_auto_start', True)

    real_enqueue = session_detection.enqueue_in_transaction

    def fail_all(db, video):
        raise RuntimeError('queue unavailable')

    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', fail_all)
    poison = service.ingest_object(db, 'inbox/poison.mov')
    healthy = service.ingest_object(db, 'inbox/healthy.mov')
    assert poison.detection_retry_at is not None and healthy.detection_retry_at is not None

    failing = {'inbox/poison.mov'}

    def selective(db, video):
        if video.object_key in failing:
            raise RuntimeError('queue unavailable')
        return real_enqueue(db, video)

    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', selective)
    # The poison head fails and backs off instead of burning the pass budget.
    assert session_detection.retry_pending_auto_starts(db, limit=1) == 0
    assert db.get(SessionDetectionJob, poison.id) is None
    db.expire_all()
    assert db.get(SessionVideo, poison.id).detection_retry_at > datetime.utcnow()
    # The next bounded pass skips the backed-off video and recovers the healthy one.
    assert session_detection.retry_pending_auto_starts(db, limit=1) == 1
    assert db.get(SessionDetectionJob, healthy.id) is not None
    assert db.get(SessionDetectionJob, poison.id) is None

    # While auto-start is on, the poison retry still holds the session alert.
    leased = session_detection.lease(db, 'mac-media-01')
    assert leased['video_id'] == healthy.id
    session_detection.complete(db, healthy.id, 'mac-media-01', leased['lease_token'], 'test', [(10.0, 9.5)])
    assert db.query(Notification).filter_by(type='session_detection').count() == 0

    # Disabled auto-start releases the hold instead of waiting on the retry.
    monkeypatch.setattr(settings, 'session_detection_auto_start', False)
    assert session_detection.retry_pending_auto_starts(db) == 0
    rows = session_detection.notify_session_ready_if_settled(
        db, session_id=healthy.session_id, owner_user_id=healthy.owner_user_id,
        recorded_date=healthy.recorded_date,
    )
    assert len(rows) == 1
    assert db.query(Notification).filter_by(type='session_detection').count() == 1

    # Re-enabling recovers the still-marked video once it is due again.
    monkeypatch.setattr(settings, 'session_detection_auto_start', True)
    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', real_enqueue)
    later = datetime.utcnow() + timedelta(minutes=6)
    assert session_detection.retry_pending_auto_starts(db, now=later) == 1
    assert db.get(SessionDetectionJob, poison.id) is not None


def test_reconcile_tick_recovers_pending_auto_starts(sessions_env, monkeypatch):
    from app.models.session_clip_triage import SessionDetectionJob
    from app.services import session_detection

    db, _, users, b2, probes = sessions_env
    b2.objects['inbox/tick.mov'] = 100
    settings = get_settings()
    monkeypatch.setattr(settings, 'session_detection_enabled', True)
    monkeypatch.setattr(settings, 'session_detection_auto_start', True)

    real_enqueue = session_detection.enqueue_in_transaction

    def fail_all(db, video):
        raise RuntimeError('queue unavailable')

    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', fail_all)
    video = service.ingest_object(db, 'inbox/tick.mov')
    assert db.get(SessionDetectionJob, video.id) is None
    db.expire_all()
    assert db.get(SessionVideo, video.id).detection_retry_at is not None

    # The advisory-locked tick recovers the marker without B2 replay or re-probe.
    monkeypatch.setattr(session_detection, 'enqueue_in_transaction', real_enqueue)
    service._reconcile_tick()
    assert db.get(SessionDetectionJob, video.id) is not None
    db.expire_all()
    assert db.get(SessionVideo, video.id).detection_retry_at is None


@pytest.mark.parametrize("probe_fails", [False, True])
def test_real_probe_holds_detection_alert_until_upload_settles(sessions_env, monkeypatch, probe_fails):
    from app.models.session_clip_triage import SessionDetectionJob
    from app.services import session_detection

    db, _, users, b2, _ = sessions_env
    monkeypatch.setattr(get_settings(), 'session_detection_enabled', True)
    monkeypatch.setattr(get_settings(), 'session_detection_auto_start', False)
    first = service.ingest_object(db, KEY)
    first_id = first.id
    session_detection.queue(db, first_id, users['alice'])
    # The scan has already been leased while the next video starts probing.
    job = db.get(SessionDetectionJob, first_id)
    job.status, job.agent_id, job.claim_token = 'running', 'test-worker', 'lease'
    job.claim_until = datetime.utcnow() + timedelta(minutes=5)
    db.commit()
    b2.objects['inbox/second.mov'] = 100

    def run_probe(_):
        second = db.query(SessionVideo).filter_by(object_key='inbox/second.mov').one()
        assert second.status == 'probing' and second.session_id is None
        session_detection.complete(db, first_id, 'test-worker', 'lease', 'test', [(10.0, 9.5)])
        assert db.query(Notification).filter_by(type='session_detection').count() == 0
        if probe_fails:
            raise RuntimeError('probe failed')
        return PROBE

    monkeypatch.setattr(service, 'run_ffprobe', run_probe)
    second = service.ingest_object(db, 'inbox/second.mov')
    assert second.status == ('failed' if probe_fails else 'ready')
    assert db.get(SessionDetectionJob, second.id) is None
    assert session_detection.sweep_settlements(db) == int(probe_fails)
    assert db.query(Notification).filter_by(type='session_detection').count() == 1


def test_training_detection_progress_includes_later_pages_and_respects_ownership(sessions_env, monkeypatch):
    from app.models.session_clip_triage import SessionDetectionJob

    db, login, users, _, _ = sessions_env
    monkeypatch.setattr(get_settings(), 'session_detection_enabled', True)
    monkeypatch.setattr(get_settings(), 'session_detection_auto_start', False)
    first = service.ingest_object(db, KEY)
    session_id, first_id = first.session_id, first.id
    db.add_all([
        SessionVideo(
            session_id=session_id, owner_user_id=users['alice'].id, bucket=first.bucket,
            object_key=f'inbox/{index}.mov', status='ready', duration_seconds=first.duration_seconds,
            size_bytes=1000, etag='recording',
        ) for index in range(100)
    ])
    db.flush()
    last = db.query(SessionVideo).order_by(SessionVideo.id.desc()).first()
    # Log in before stamping the jobs: the ETA shrinks by every second between
    # `now` and the request, and password hashing is slow on a loaded runner.
    alice = login('alice')
    now = datetime.utcnow()
    db.add_all([
        SessionDetectionJob(session_video_id=first_id, source_etag=first.etag, status='complete'),
        SessionDetectionJob(session_video_id=last.id, source_etag=last.etag, status='running',
                            started_at=now - timedelta(minutes=2), progress=0.5,
                            claim_until=now + timedelta(minutes=5)),
    ])
    last_id = last.id
    db.commit()
    root = f'/api/v1/shared-sessions/{session_id}'
    result = alice.get(root).json()
    assert len(result['videos']) == 100
    assert all(v['id'] != last_id for v in result['videos'])
    summary = result['detection_progress']
    assert summary == {'done': 1, 'total': 2, 'progress': 0.75, 'running': 1, 'queued': 0,
                       'etaSeconds': pytest.approx(120, abs=2)}
    assert alice.get(f'{root}/detection-progress').json() == {**summary, 'etaSeconds': pytest.approx(120, abs=2)}
    assert login('viewer').get(f'{root}/detection-progress').json() is None


def test_detector_rerun_dedups_by_whole_milliseconds(sessions_env):
    """+600 ms is the same dive even where float subtraction lands just above 0.6 s."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.models.session_clip_triage import SessionClipCandidate
    from app.services import session_detection

    db, _, _, _, _ = sessions_env
    video = service.ingest_object(db, KEY)
    job = SimpleNamespace(requested_by=video.owner_user_id)
    # Every anchor here fails `abs((t + 0.6) - t) <= 0.6` in binary floats.
    anchors = [1.0, 3.0, 16.0, 18.0, 20.0]
    assert all(abs(round(t + 0.6, 3) - t) > 0.6 for t in anchors)
    first = session_detection._write_run(db, video, job, 'test', [(t, 1.0) for t in anchors + [100.0]])
    assert first.created_count == 6
    reviewed = {c.detector_meta['t_s']: c for c in db.query(SessionClipCandidate).filter_by(session_video_id=video.id)}
    reviewed[1.0].triage_status, reviewed[1.0].reject_reason = 'rejected', 'not_a_dive'
    reviewed[3.0].triage_status = 'kept'
    db.flush()

    rerun = session_detection._write_run(
        db, video, job, 'test', [(t + 0.6, 2.0) for t in anchors] + [(100.601, 2.0)],
    )
    assert (rerun.created_count, rerun.deduped_count) == (1, 5)
    rows = db.query(SessionClipCandidate).filter_by(session_video_id=video.id).all()
    assert sorted(c.detector_meta['t_s'] for c in rows) == anchors + [100.0, 100.601]
    assert reviewed[1.0].triage_status == 'rejected' and reviewed[3.0].triage_status == 'kept'

    # A timestamp that only rounds past the end of the video is outside it.
    with pytest.raises(HTTPException) as exc:
        session_detection._write_run(db, video, job, 'test', [(video.duration_seconds - 0.0001, 1.0)])
    assert exc.value.status_code == 422
