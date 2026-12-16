"""v5 "lite" rendition: ~0.6 Mbps 360p for weak links (metro).

Covers which packages carry it, the server's slot decision, completeness of
the migration (a v5 package without lite is not complete) and the read
contract (status payload, small-source alias, HLS ladder floor).
"""
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.services import media_migration as mm
from app.services import web_packages as wp
from app.services.derivative_read import hls_roles, resolve_clip_derivatives
from app.services.media_keys import lite_expected
from backend.tests.test_media_migration import _clip, _ledger, env

V5 = "ffmpeg-h264-web-v5"


@pytest.fixture
def v5(env, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "media_derivative_transform_version", V5)
    monkeypatch.setattr(settings, "media_derivative_served_transform_versions", V5)
    monkeypatch.setattr(settings, "media_hls_transform_versions", V5)
    return env


@pytest.mark.parametrize("version,w,h,expected", [
    (V5, 1920, 1080, True),
    (V5, 1080, 1920, True),
    (V5, 640, 360, False),   # its Light is already 360p
    (V5, None, None, True),  # unknown dims: the encoder makes it for any real source
    ("ffmpeg-h264-web-v4", 1920, 1080, False),
])
def test_lite_belongs_to_v5_packages_of_sources_above_360p(version, w, h, expected):
    assert lite_expected(version, w, h) is expected


def _job(version, w, h):
    return SimpleNamespace(finalized_slots={
        "source_sha256": "a" * 64, "source_revision_id": 1, "source_width": w, "source_height": h,
        "transform_version": version, "hq_aliased_to": None, "slots": {},
    })


def test_server_adds_the_lite_slot_from_version_and_source_dims_never_the_worker():
    job = _job(V5, 1920, 1080)
    applicable = wp.check_small_source_alias(
        db=None, job=job, slot="light", hq_aliased_to=None, claimed_w=None, claimed_h=None,
        probed_w=1280, probed_h=720, source_sha256="a" * 64)
    assert sorted(applicable) == ["hq", "light", "lite", "poster"]
    assert sorted(wp.check_small_source_alias(
        db=None, job=job, slot="lite", hq_aliased_to=None, claimed_w=None, claimed_h=None,
        probed_w=640, probed_h=360, source_sha256="a" * 64)) == ["hq", "light", "lite", "poster"]
    with pytest.raises(ValueError, match="lite dims"):
        wp.check_small_source_alias(
            db=None, job=job, slot="lite", hq_aliased_to=None, claimed_w=None, claimed_h=None,
            probed_w=1280, probed_h=720, source_sha256="a" * 64)
    # v4 packages have no lite: the slot is refused.
    with pytest.raises(ValueError, match="not part of this package"):
        wp.check_small_source_alias(
            db=None, job=_job("ffmpeg-h264-web-v4", 1920, 1080), slot="lite", hq_aliased_to=None,
            claimed_w=None, claimed_h=None, probed_w=640, probed_h=360, source_sha256="a" * 64)
    # A 360p source: Light is the small file, no lite slot.
    small = _job(V5, 640, 360)
    assert sorted(wp.check_small_source_alias(
        db=None, job=small, slot="light", hq_aliased_to="light", claimed_w=None, claimed_h=None,
        probed_w=640, probed_h=360, source_sha256="a" * 64)) == ["light", "poster"]


def test_a_v5_package_is_complete_only_with_its_lite(v5):
    asset, sha = _clip(v5, 1)
    _ledger(v5, asset.video_uuid, sha, roles=("hq", "light", "poster"))
    assert mm.package_state(v5, asset.video_uuid, V5)["state"] == "incomplete"
    _ledger(v5, asset.video_uuid, sha, roles=("lite",))
    assert mm.package_state(v5, asset.video_uuid, V5)["state"] == "complete"
    blob = mm.package_state(v5, asset.video_uuid, V5)["blob"]
    assert mm._bulk_package_complete(v5, {asset.video_uuid: (sha, blob)}, V5)[asset.video_uuid]["complete"]


def test_status_offers_lite_and_hls_uses_it_as_the_floor(v5):
    asset, sha = _clip(v5, 2)
    _ledger(v5, asset.video_uuid, sha, roles=("hq", "light", "lite", "poster"))
    clip = resolve_clip_derivatives(v5, asset.video_uuid)
    payload = clip.to_status_payload()
    assert payload["lite"]["state"] == "ready" and payload["lite"]["playback_url"]
    assert payload["lite"]["aliased_to"] is None
    assert [role.role for role in hls_roles(clip)] == ["light", "hq", "lite"]


def test_a_small_source_lite_is_its_light(v5):
    asset, sha = _clip(v5, 3, width=640, height=360)
    _ledger(v5, asset.video_uuid, sha, roles=("light", "poster"))
    clip = resolve_clip_derivatives(v5, asset.video_uuid)
    lite = clip.roles["lite"]
    assert lite.state == "ready" and lite.aliased_to == "light"
    assert lite.revision_id == clip.roles["light"].revision_id
    assert "lite" not in [role.role for role in hls_roles(clip)]


def test_an_older_small_light_is_never_offered_as_lite(env, monkeypatch):
    # A v4 Light keeps its own bitrate: the weak-link start stays the proxy.
    v4 = "ffmpeg-h264-web-v4"
    settings = get_settings()
    monkeypatch.setattr(settings, "media_derivative_transform_version", v4)
    monkeypatch.setattr(settings, "media_derivative_served_transform_versions", v4)
    asset, sha = _clip(env, 4, width=640, height=360)
    _ledger(env, asset.video_uuid, sha, roles=("light", "poster"))
    clip = resolve_clip_derivatives(env, asset.video_uuid)
    assert clip.roles["light"].state == "ready"
    assert clip.roles["lite"].state != "ready"
    assert clip.to_status_payload()["lite"]["playback_url"] is None
