"""A package retry adopts slots an earlier attempt already made durable.

Scenario from prod (2026-12-16): job A published hq/light/lite on one Mac,
then lost its lease (agent redeploy). The migration queued job B for the same
dive; another Mac re-encoded it, its bytes differed (x264 on Intel vs Apple
silicon), and every slot failed with "derivative identity already ready with
different bytes", burning the item's attempts. The ready row must stay
immutable, but job B must adopt it instead of failing.
"""

from datetime import datetime

import pytest

from app.config import get_settings
from app.models.media import MediaAgent, MediaJob
from app.models.media_backbone import MediaBlobLocation, MediaDerivative
from app.schemas.media import MediaJobLeaseRequest
from tests.test_web_package_fenced_slots_d3b2 import (
    _TINY_JPEG,
    FakeS3,
    _agent,
    _asset,
    _package_job,
    _seed_camera_source,
    _sha,
    _slot_file,
)

APPLICABLE = ["hq", "light", "poster"]


@pytest.fixture()
def prod_packages(monkeypatch):
    from app.services import b2_presign

    class _FakeSigned:
        url = "https://b2.test/signed-object"

    monkeypatch.setattr(b2_presign, "presign_get", lambda **kw: _FakeSigned())
    settings = get_settings()
    monkeypatch.setattr(settings, "media_web_packages_enabled", True)
    monkeypatch.setattr(settings, "b2_upload_key_id", "k")
    monkeypatch.setattr(settings, "b2_upload_key_secret", "s")
    monkeypatch.setattr(settings, "b2_upload_region", "r")
    monkeypatch.setattr(settings, "b2_upload_environment", "prod")
    return settings


def _lease(db, agent_id):
    from app.services import media_jobs as mj

    leased = mj.lease_media_jobs(db, MediaJobLeaseRequest(
        agent_id=agent_id, capabilities=["web_package"], max_jobs=1, supports_lease_token=True))
    db.commit()
    return leased[0]


def _publish(db, monkeypatch, tmp_path, *, job, lease, agent_id, slot, data, s3, adopt, token=None):
    import app.services.web_packages as wp
    from app.services.derivative_publisher import build_publication_context, publish_derivative
    from app.services.media_keys import get_derivative_transform_version

    monkeypatch.setattr(wp, "validate_slot_artifact", lambda **kw: {"width": 1280, "height": 720})
    ctx = build_publication_context(db, video_uuid=job.asset.video_uuid, role=slot)
    tv = lease.transform_version or get_derivative_transform_version()
    guard = wp.make_slot_guard(
        job_id=job.id, agent_id=agent_id, lease_token=token or lease.lease_token,
        claimed_source_sha256=ctx.source_blob_sha256, slot=slot, applicable=APPLICABLE,
        hq_aliased_to=None, transform_version=tv, claimed_transform_version=tv)
    path = _slot_file(tmp_path, f"{agent_id}-{slot}.bin", data)
    return publish_derivative(db, ctx, path, s3_client=s3, pre_commit_hook=guard,
                              adopt_ready_identity=adopt)


def _first_attempt_lost_after_two_slots(db, monkeypatch, tmp_path):
    """Job A (mac-media-01) makes hq + light durable, then fails (lease lost)."""
    _agent(db, "mac-media-01", ["web_package"])
    db.add(MediaAgent(id="mac-m2-joker", hostname="mac-m2.local", api_key_sha256=_sha(b"joker-key"),
                      active=True, leasing_enabled=True, capabilities=["web_package"]))
    db.flush()
    asset = _asset(db)
    _seed_camera_source(db, asset.video_uuid)
    job_a = _package_job(db, asset)
    lease_a = _lease(db, "mac-media-01")
    s3 = FakeS3()
    for slot in ("hq", "light"):
        _publish(db, monkeypatch, tmp_path, job=job_a, lease=lease_a, agent_id="mac-media-01",
                 slot=slot, data=_TINY_JPEG + b"intel-" + slot.encode(), s3=s3, adopt=True)
    job_a = db.get(MediaJob, job_a.id)
    job_a.status = "failed"
    job_a.claimed_by = None
    job_a.claimed_until = None
    job_a.completed_at = datetime.utcnow()
    db.commit()
    job_b = _package_job(db, asset)
    db.commit()
    lease_b = _lease(db, "mac-m2-joker")
    assert lease_b.job_id == job_b.id
    return asset, job_b, lease_b, s3


def _ready_sha(db, video_uuid, role):
    row = db.query(MediaDerivative).filter_by(video_uuid=video_uuid, role=role).one()
    assert row.status == "ready"
    return row.derivative_blob_sha256


def test_retry_on_another_mac_adopts_durable_slots_and_finishes(test_db, prod_packages, monkeypatch, tmp_path):
    from app.services.web_packages import get_finalized_state

    asset, job_b, lease_b, s3 = _first_attempt_lost_after_two_slots(test_db, monkeypatch, tmp_path)
    intel_hq = _ready_sha(test_db, asset.video_uuid, "hq")
    intel_light = _ready_sha(test_db, asset.video_uuid, "light")
    uploads_before = set(s3.objects)

    for slot in ("hq", "light"):
        out = _publish(test_db, monkeypatch, tmp_path, job=job_b, lease=lease_b, agent_id="mac-m2-joker",
                       slot=slot, data=_TINY_JPEG + b"m2-" + slot.encode(), s3=s3, adopt=True)
        assert out["adopted"] is True and out["status"] == "ready"
    # Nothing uploaded for the adopted slots; the ready rows are untouched.
    assert set(s3.objects) == uploads_before
    assert _ready_sha(test_db, asset.video_uuid, "hq") == intel_hq
    assert _ready_sha(test_db, asset.video_uuid, "light") == intel_light

    out = _publish(test_db, monkeypatch, tmp_path, job=job_b, lease=lease_b, agent_id="mac-m2-joker",
                   slot="poster", data=_TINY_JPEG, s3=s3, adopt=True)
    assert "adopted" not in out
    test_db.refresh(job_b)
    assert job_b.status == "ready"
    slots = get_finalized_state(job_b)["slots"]
    # The job records the bytes that are really served.
    assert slots["hq"]["derivative_sha256"] == intel_hq
    assert slots["light"]["derivative_sha256"] == intel_light
    assert slots["poster"]["derivative_sha256"] == _sha(_TINY_JPEG)


def test_without_adoption_the_conflict_is_unchanged(test_db, prod_packages, monkeypatch, tmp_path):
    from app.services.derivative_publisher import DerivativeIdentityConflict

    asset, job_b, lease_b, s3 = _first_attempt_lost_after_two_slots(test_db, monkeypatch, tmp_path)
    with pytest.raises(DerivativeIdentityConflict):
        _publish(test_db, monkeypatch, tmp_path, job=job_b, lease=lease_b, agent_id="mac-m2-joker",
                 slot="hq", data=_TINY_JPEG + b"m2-hq", s3=s3, adopt=False)


def test_ready_bytes_without_a_verified_replica_are_not_adopted(test_db, prod_packages, monkeypatch, tmp_path):
    from app.services.derivative_publisher import DerivativeIdentityConflict
    from app.services.web_packages import get_finalized_state

    asset, job_b, lease_b, s3 = _first_attempt_lost_after_two_slots(test_db, monkeypatch, tmp_path)
    intel_hq = _ready_sha(test_db, asset.video_uuid, "hq")
    for loc in test_db.query(MediaBlobLocation).filter_by(blob_sha256=intel_hq).all():
        loc.verified = False
    test_db.commit()
    with pytest.raises(DerivativeIdentityConflict):
        _publish(test_db, monkeypatch, tmp_path, job=job_b, lease=lease_b, agent_id="mac-m2-joker",
                 slot="hq", data=_TINY_JPEG + b"m2-hq", s3=s3, adopt=True)
    test_db.refresh(job_b)
    assert "hq" not in get_finalized_state(job_b).get("slots", {})


def test_adoption_is_still_fenced_by_the_lease(test_db, prod_packages, monkeypatch, tmp_path):
    from app.services.derivative_publisher import FencedSlotConflict
    from app.services.web_packages import get_finalized_state

    asset, job_b, lease_b, s3 = _first_attempt_lost_after_two_slots(test_db, monkeypatch, tmp_path)
    with pytest.raises(FencedSlotConflict):
        _publish(test_db, monkeypatch, tmp_path, job=job_b, lease=lease_b, agent_id="mac-m2-joker",
                 slot="hq", data=_TINY_JPEG + b"m2-hq", s3=s3, adopt=True, token="stale-token")
    test_db.refresh(job_b)
    assert "hq" not in get_finalized_state(job_b).get("slots", {})


def test_slot_route_publishes_with_adoption(monkeypatch):
    """The package slot route is the caller that must opt in."""
    import inspect

    from app.api.v1 import media

    source = inspect.getsource(media.publish_package_slot)
    assert "adopt_ready_identity=True" in source


@pytest.mark.parametrize("mutation", ["other_bucket", "extra_replica_other_bucket", "unverified"])
def test_only_a_replica_playback_trusts_is_adopted(test_db, prod_packages, monkeypatch, tmp_path, mutation):
    from app.services.derivative_publisher import DerivativeIdentityConflict
    from app.services.web_packages import get_finalized_state

    asset, job_b, lease_b, s3 = _first_attempt_lost_after_two_slots(test_db, monkeypatch, tmp_path)
    intel_hq = _ready_sha(test_db, asset.video_uuid, "hq")
    loc = test_db.query(MediaBlobLocation).filter_by(blob_sha256=intel_hq, environment="prod").one()
    if mutation == "other_bucket":
        loc.bucket = "some-legacy-bucket"
    elif mutation == "unverified":
        loc.verified = False
    else:
        test_db.add(MediaBlobLocation(blob_sha256=intel_hq, environment="prod", storage_backend="b2",
                                      bucket="some-legacy-bucket", object_key="legacy/key", verified=True))
    test_db.commit()
    with pytest.raises(DerivativeIdentityConflict):
        _publish(test_db, monkeypatch, tmp_path, job=job_b, lease=lease_b, agent_id="mac-m2-joker",
                 slot="hq", data=_TINY_JPEG + b"m2-hq", s3=s3, adopt=True)
    test_db.refresh(job_b)
    assert "hq" not in get_finalized_state(job_b).get("slots", {})
