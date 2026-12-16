"""D5 shared durable-derivative read contract (read-only).

Single backend selector for the durable ``hq`` / ``light`` / ``poster``
web renditions. Every consumer (Library status + player, evaluation
status) derives its derivative URLs from here instead of local
precedence hacks.

Selection rules (fail closed, never a "ready" lie):

* ONLY a ``media_derivatives`` row with ``status == 'ready'`` whose
  ``(video_uuid, source_blob_sha256, role, transform_version)`` matches
  the clip's CURRENT canonical camera-original source revision AND the
  current ``MEDIA_DERIVATIVE_TRANSFORM_VERSION`` is servable. Any other
  row state (``verifying`` / ``stale`` / ``superseded`` / absent) is
  reported honestly and yields NO playback URL.
* The derivative bytes must have EXACTLY ONE verified location in the
  serving environment's allowlisted bucket (PROD by default). Zero
  locations, several locations, a non-B2 backend or a wrong bucket all
  report ``unavailable`` — DEV-only publishes never count as ready.
* NO fallback to an arbitrary newest-original or newest-derivative row:
  a ready derivative of an OLD source is ``stale`` data once the source
  moves, never served as current.
* Small-source HQ alias: when no distinct HQ was encoded (source short
  side below the HQ floor) the HQ choice resolves to the durable light
  proof and reports ``aliased_to == 'light'``. Unknown source dims
  refuse the alias fail-closed (HQ stays missing).
* Read-only: no jobs, no conversions, no cache/ledger writes, no
  backfill. Playback URLs are the EXISTING revision-bound grant route
  (``GET /api/v1/media/revisions/{id}/play``); authZ, presign TTL,
  grant ledger and no-store 302 semantics are that route's, unchanged.

Poster uses the same revision route (302 to a presigned B2 JPEG); grid
tiles intentionally stay local-only (batch endpoint unchanged) so a
scroll mints no grants.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Optional

from sqlalchemy.orm import Session

from contextvars import ContextVar
from urllib.parse import urlsplit

from app.config import get_settings
from app.services.media_keys import LITE_SHORT_SIDE, LITE_TRANSFORM_VERSIONS

DERIVATIVE_ROLES = ("hq", "light", "lite", "poster")

# Source short side below this floor means the encoder never produced a
# distinct HQ (no upscale); the HQ choice aliases the durable light proof.
HQ_SHORT_SIDE_FLOOR = 1080

# States with a playback_url: only "ready" (distinct bytes or an honest
# light alias). Every other state is reported without a URL.
SERVABLE_STATES = frozenset({"ready"})


@dataclass(frozen=True)
class DerivativeDecision:
    """One role's honest read state for the current source + transform."""

    role: str
    state: str  # ready|aliased-missing... see below
    revision_id: Optional[int] = None
    playback_url: Optional[str] = None
    derivative_id: Optional[int] = None
    source_revision_id: Optional[int] = None
    aliased_to: Optional[str] = None
    # Machine reason for non-servable states (missing|preparing|stale|
    # superseded|unavailable|no-source). Never user-facing verbatim.
    reason: Optional[str] = None
    # Transform version of the row this decision came from (cutover can
    # serve roles from different versions).
    transform_version: Optional[str] = None


@dataclass(frozen=True)
class ClipDerivatives:
    """Whole-clip derivative read for one canonical source + transform."""

    video_uuid: str
    source_revision_id: Optional[int] = None
    source_sha256: Optional[str] = None
    transform_version: Optional[str] = None
    roles: dict = field(default_factory=dict)
    # Honest choice hints. `start` is the default starter (light for a
    # fast first frame); `recommended` the explicit quality pick.
    start: Optional[str] = None
    recommended: Optional[str] = None

    def to_status_payload(self) -> dict[str, Any]:
        # Single-rendition HLS for an explicit Light/HQ choice: Apple's player
        # starts a fragmented MP4 far faster through a playlist (~0.8 s) than
        # as a progressive file (3-6 s). An HQ aliased to Light shares it.
        hls_revisions = {role.revision_id for role in hls_roles(self)}
        return {
            "source_revision_id": self.source_revision_id,
            "transform_version": self.transform_version,
            "start": self.start,
            "recommended": self.recommended,
            # Adaptive HLS available (/media/{uuid}/hls.m3u8); a hint, the
            # playlist route re-proves everything.
            "hls": hls_mode(self),
            "hq": _role_payload(self.roles.get("hq"), hls_revisions),
            "light": _role_payload(self.roles.get("light"), hls_revisions),
            "lite": _role_payload(self.roles.get("lite"), hls_revisions),
            "poster": _role_payload(self.roles.get("poster")),
        }


def hls_transform_versions() -> frozenset[str]:
    """Transform versions whose packages are fragmented MP4 (HLS-ready)."""
    raw = get_settings().media_hls_transform_versions
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def hls_mode(clip: Optional["ClipDerivatives"]) -> Optional[str]:
    """Which players may use the clip's HLS: ``apple``, ``all`` or None.

    ``apple``: only Apple's native player, which reads B2 without CORS.
    """
    if not hls_roles(clip):
        return None
    return current_hls_player_mode()


# Host (``name[:port]``) of the request being served, set per request by the
# media router; read by the HLS hints.
_request_host: ContextVar[Optional[str]] = ContextVar("media_request_host", default=None)


def note_request_host(host: Optional[str]) -> None:
    _request_host.set((host or "").strip().lower() or None)


def current_hls_player_mode() -> str:
    """``all`` when this request's origin is one the bucket CORS admits.

    Only Apple's native player reads B2 segments without CORS; every other
    player (hls.js) must be on an origin listed in MEDIA_HLS_CORS_ORIGINS.
    """
    host = _request_host.get()
    if not host:
        return "apple"
    allowed = {
        urlsplit(origin.strip()).netloc.lower()
        for origin in get_settings().media_hls_cors_origins.split(",")
        if origin.strip()
    }
    return "all" if host in allowed else "apple"


def hls_roles(clip: Optional["ClipDerivatives"]) -> list["DerivativeDecision"]:
    """Ready roles servable as HLS variants, Light first; empty if none.

    Light must be ready in an HLS version (it is the safe start). HQ joins
    when it is a distinct ready rendition in an HLS version; an HQ aliased to
    Light adds nothing. Lite (v5+) joins last the same way: the player's
    floor on a weak link (metro tunnels) instead of a stall.
    """
    if clip is None:
        return []
    versions = hls_transform_versions()
    light = clip.roles.get("light")
    if light is None or light.state != "ready" or light.revision_id is None or light.transform_version not in versions:
        return []
    roles = [light]
    hq = clip.roles.get("hq")
    if (
        hq is not None and hq.state == "ready" and hq.revision_id is not None
        and not hq.aliased_to and hq.transform_version in versions
    ):
        roles.append(hq)
    lite = clip.roles.get("lite")
    if (
        lite is not None and lite.state == "ready" and lite.revision_id is not None
        and not lite.aliased_to and lite.transform_version in versions
    ):
        roles.append(lite)
    return roles


def _role_payload(decision: Optional[DerivativeDecision], hls_revisions: frozenset | set = frozenset()) -> dict[str, Any]:
    if decision is None:
        return {"state": "missing", "playback_url": None, "revision_id": None, "aliased_to": None, "hls_url": None}
    servable = decision.state == "ready" and decision.revision_id in hls_revisions
    return {
        "state": decision.state,
        "playback_url": decision.playback_url,
        "revision_id": decision.revision_id,
        "aliased_to": decision.aliased_to,
        "hls_url": f"/api/v1/media/revisions/{int(decision.revision_id)}/hls.m3u8" if servable else None,
    }


def _current_transform_version(explicit: Optional[str] = None) -> str:
    if explicit:
        return explicit
    return get_settings().media_derivative_transform_version


def _served_transform_versions(explicit: Optional[str] = None) -> list[str]:
    """Versions the read path may serve, newest first (explicit = only that)."""
    if explicit:
        return [explicit]
    settings = get_settings()
    configured = [item.strip() for item in settings.media_derivative_served_transform_versions.split(",") if item.strip()]
    versions = configured or [settings.media_derivative_transform_version]
    return list(dict.fromkeys(versions))




def _short_side(blob) -> Optional[int]:
    try:
        width = int(blob.width) if blob.width is not None else None
        height = int(blob.height) if blob.height is not None else None
    except (TypeError, ValueError):
        return None
    if not width or not height or width <= 0 or height <= 0:
        return None
    return min(width, height)



def _preload_clip_rows(db: Session, video_uuid: str, source_sha: str, versions: list[str], environment: str):
    """Everything one clip's resolution reads, in three bounded queries.

    - newest ledger row per (role, version) for the current source;
    - the newest backbone revision per (derivative sha, role semantics);
    - each derivative blob's first ``TRUSTED_REPLICA_PROBE + 1`` verified
      replicas, judged by the same rule as ``trusted_prod_location``.
    """
    from sqlalchemy import select, union_all
    from app.models.media_backbone import MediaBlobLocation, MediaDerivative, MediaRevision
    from app.services.media_backbone import DERIVATIVE_ROLE_TO_SEMANTICS, TRUSTED_REPLICA_PROBE, evaluate_trusted_replicas

    settings = get_settings()
    rows: dict = {}
    for row in (
        db.query(MediaDerivative)
        .filter(
            MediaDerivative.video_uuid == video_uuid,
            MediaDerivative.source_blob_sha256 == source_sha,
            MediaDerivative.role.in_(list(DERIVATIVE_ROLES)),
            MediaDerivative.transform_version.in_(versions),
        )
        .order_by(MediaDerivative.id.desc())
        .all()
    ):
        rows.setdefault((row.role, row.transform_version), row)
    ready_shas = {row.derivative_blob_sha256 for row in rows.values() if row.status == "ready"}
    revisions: dict = {}
    locations: dict = {}
    if not ready_shas:
        return rows, revisions, locations
    semantics = [DERIVATIVE_ROLE_TO_SEMANTICS.get(role, f"derived_{role}") for role in DERIVATIVE_ROLES]
    for revision in (
        db.query(MediaRevision)
        .filter(
            MediaRevision.video_uuid == video_uuid,
            MediaRevision.blob_sha256.in_(ready_shas),
            MediaRevision.rendition_semantics.in_(semantics),
        )
        .order_by(MediaRevision.id.desc())
        .all()
    ):
        revisions.setdefault((revision.blob_sha256, revision.rendition_semantics), revision)
    # Per-blob bounded lookups (the same ORDER BY id LIMIT probe+1 as
    # trusted_prod_location), sent as ONE statement: database work stays
    # bounded per blob however long a blob's replica history grows.
    per_blob = [
        select(MediaBlobLocation.id)
        .where(
            MediaBlobLocation.blob_sha256 == sha,
            MediaBlobLocation.environment == environment,
            MediaBlobLocation.verified.is_(True),
        )
        .order_by(MediaBlobLocation.id.asc())
        .limit(TRUSTED_REPLICA_PROBE + 1)
        .subquery()
        for sha in sorted(ready_shas)
    ]
    bounded_ids = union_all(*(select(sub.c.id) for sub in per_blob)).subquery()
    by_sha: dict = {}
    for location in (
        db.query(MediaBlobLocation)
        .filter(MediaBlobLocation.id.in_(select(bounded_ids.c.id)))
        .order_by(MediaBlobLocation.id.asc())
        .all()
    ):
        by_sha.setdefault(location.blob_sha256, []).append(location)
    expected_bucket = settings.media_backbone_prod_bucket if environment == "prod" else settings.media_backbone_dev_bucket
    for sha in ready_shas:
        location, deny = evaluate_trusted_replicas(by_sha.get(sha, []), expected_bucket)
        locations[sha] = (location, None if deny is None else {
            "not_found": "no_verified_location", "ambiguous": "ambiguous_location", "untrusted": "untrusted_location",
        }.get(deny, deny))
    return rows, revisions, locations


def _decide_role(role: str, row, revisions: dict, locations: dict, source_revision_id: int) -> "DerivativeDecision":
    """One role's decision for one version, from preloaded rows (no queries)."""
    from app.services.media_backbone import DERIVATIVE_ROLE_TO_SEMANTICS

    if row is None:
        return DerivativeDecision(role=role, state="missing", source_revision_id=source_revision_id, reason="no_derivative_row")
    if row.status != "ready":
        state = {"verifying": "preparing", "stale": "stale", "superseded": "superseded"}.get(row.status, "unavailable")
        return DerivativeDecision(
            role=role, state=state, derivative_id=row.id, source_revision_id=source_revision_id, reason=f"ledger_{row.status}",
        )
    semantics = DERIVATIVE_ROLE_TO_SEMANTICS.get(role, f"derived_{role}")
    revision = revisions.get((row.derivative_blob_sha256, semantics))
    if revision is None:
        return DerivativeDecision(
            role=role, state="unavailable", derivative_id=row.id, source_revision_id=source_revision_id,
            reason="ledger_ready_without_backbone_revision",
        )
    _location, deny = locations.get(row.derivative_blob_sha256, (None, "no_verified_location"))
    if deny is not None:
        return DerivativeDecision(
            role=role, state="unavailable", derivative_id=row.id, source_revision_id=source_revision_id, reason=deny,
        )
    return DerivativeDecision(
        role=role,
        state="ready",
        revision_id=int(revision.id),
        playback_url=f"/api/v1/media/revisions/{int(revision.id)}/play",
        derivative_id=row.id,
        source_revision_id=source_revision_id,
    )


def resolve_clip_derivatives(
    db: Session,
    video_uuid: str,
    *,
    transform_version: Optional[str] = None,
    environment: str = "prod",
) -> ClipDerivatives:
    """Resolve the servable durable derivatives for one clip (read-only)."""
    from app.services.derivative_publisher import MissingSourceError, resolve_canonical_source_revision

    versions = _served_transform_versions(transform_version)
    version = versions[0]
    try:
        source_revision, source_blob, _source_location = resolve_canonical_source_revision(db, video_uuid)
    except MissingSourceError:
        missing = {
            role: DerivativeDecision(role=role, state="missing", reason="no_canonical_source")
            for role in DERIVATIVE_ROLES
        }
        return ClipDerivatives(
            video_uuid=video_uuid,
            transform_version=version,
            roles=missing,
            start=None,
            recommended=None,
        )
    except ValueError:
        missing = {
            role: DerivativeDecision(role=role, state="missing", reason="invalid_video_uuid")
            for role in DERIVATIVE_ROLES
        }
        return ClipDerivatives(
            video_uuid=video_uuid,
            transform_version=version,
            roles=missing,
            start=None,
            recommended=None,
        )

    source_sha = source_revision.blob_sha256
    source_revision_id = int(source_revision.id)
    short_side = _short_side(source_blob)

    decisions: dict[str, DerivativeDecision] = {}
    rows, revisions, locations = _preload_clip_rows(db, video_uuid, source_sha, versions, environment)
    for role in DERIVATIVE_ROLES:
        # Newest servable version wins; an older ready version keeps serving
        # while a newer one is missing or still verifying (cutover). Every
        # candidate must belong to the CURRENT canonical source.
        chosen: Optional[DerivativeDecision] = None
        first_seen: Optional[DerivativeDecision] = None
        for candidate_version in versions:
            decision = _decide_role(
                role, rows.get((role, candidate_version)), revisions, locations, source_revision_id,
            )
            if decision.reason != "no_derivative_row":
                decision = replace(decision, transform_version=candidate_version)
            if decision.state == "ready":
                chosen = decision
                break
            if first_seen is None and decision.reason != "no_derivative_row":
                first_seen = decision
        decisions[role] = chosen or first_seen or DerivativeDecision(
            role=role,
            state="missing",
            source_revision_id=source_revision_id,
            reason="no_derivative_row",
        )

    # Small-source HQ alias: ONLY when the producer never recorded a
    # distinct HQ for this source + transform (no ledger row at all) and
    # the coded short side is below the floor does the HQ choice resolve
    # to the durable light proof. A recorded HQ row that is not servable
    # (stale/superseded/verifying/unavailable) is NEVER aliased: it proves
    # a distinct HQ was attempted, so serving light as HQ would hide the
    # honest ledger state (and the coded-dims inference is unreliable for
    # anamorphic SAR-adjusted or rotated sources — the encoder plans from
    # SAR-adjusted display dims, see PR143 SAR!=1 residual). Unknown dims
    # refuse the alias fail-closed.
    hq = decisions["hq"]
    light = decisions["light"]
    if hq.reason == "no_derivative_row" and light.state == "ready":
        if short_side is not None and short_side < HQ_SHORT_SIDE_FLOOR:
            decisions["hq"] = DerivativeDecision(
                role="hq",
                state="ready",
                revision_id=light.revision_id,
                playback_url=light.playback_url,
                derivative_id=light.derivative_id,
                source_revision_id=source_revision_id,
                aliased_to="light",
            )

    # Small-source lite alias: a source at or below the lite size has no
    # distinct lite (the encoder makes none); its Light is already that small.
    # Only a Light from a Lite-capable version (v5+, capped like Lite): an
    # older Light keeps its own bitrate, so the weak-link start stays the proxy.
    lite = decisions["lite"]
    if (
        lite.reason == "no_derivative_row" and light.state == "ready"
        and light.transform_version in LITE_TRANSFORM_VERSIONS
    ):
        if short_side is not None and short_side <= LITE_SHORT_SIDE:
            decisions["lite"] = DerivativeDecision(
                role="lite",
                state="ready",
                revision_id=light.revision_id,
                playback_url=light.playback_url,
                derivative_id=light.derivative_id,
                source_revision_id=source_revision_id,
                aliased_to="light",
            )

    hq_ready = decisions["hq"].state == "ready"
    light_ready = decisions["light"].state == "ready"
    if light_ready:
        start, recommended = "light", ("hq" if hq_ready else "light")
    elif hq_ready:
        start, recommended = "hq", "hq"
    else:
        start, recommended = "original", "original"

    # Report the version actually serving Light (players size their network
    # estimate from it); the produced version otherwise.
    served_version = decisions["light"].transform_version if light_ready else None
    return ClipDerivatives(
        video_uuid=video_uuid,
        source_revision_id=source_revision_id,
        source_sha256=source_sha,
        transform_version=served_version or version,
        roles=decisions,
        start=start,
        recommended=recommended,
    )


def _is_missing_ledger_table(exc: BaseException) -> bool:
    """Whether this DB error is the absent pre-D1 derivative ledger.

    SQLite reports ``no such table: media_derivatives`` (OperationalError);
    Postgres reports undefined-table ``42P01`` ... does not exist
    (ProgrammingError). Anything else — a dead connection, a bad row, a
    bug — is NOT an old schema and must propagate.
    """
    orig = getattr(exc, "orig", None)
    if orig is not None:
        if getattr(orig, "pgcode", None) == "42P01":
            # Narrow: 42P01 fires for ANY missing relation. Only the
            # ledger table itself counts as an old schema; a missing
            # source/aux table must propagate (real 42P01 message names
            # the relation, e.g. relation "media_derivatives" does not
            # exist).
            combined = f"{orig} {exc}".lower()
            return "media_derivatives" in combined
        text = str(orig).lower()
        if "media_derivatives" in text and (
            "does not exist" in text or "no such table" in text or "undefined" in text
        ):
            return True
    text = str(exc).lower()
    return "media_derivatives" in text and (
        "no such table" in text or "does not exist" in text or "undefined" in text
    )


def safe_resolve_clip_derivatives(
    db: Session,
    video_uuid: str,
    *,
    transform_version: Optional[str] = None,
    environment: str = "prod",
) -> Optional[ClipDerivatives]:
    """Old-schema-tolerant wrapper around :func:`resolve_clip_derivatives`.

    Returns ``None`` ONLY when the derivative ledger table itself is
    absent (pre-D1 database): legacy status keeps serving, derivatives
    stay undisclosed. Any other DB error propagates — unrelated failures
    must never masquerade as "no derivatives".

    The probe runs in a SAVEPOINT so the aborted statement does not leave
    the caller's transaction broken (on Postgres a failed statement
    poisons the whole transaction until rollback; without the savepoint
    every legacy query after the probe would fail).
    """
    from sqlalchemy.exc import OperationalError, ProgrammingError

    savepoint = db.begin_nested()
    try:
        clip = resolve_clip_derivatives(
            db, video_uuid, transform_version=transform_version, environment=environment
        )
    except (OperationalError, ProgrammingError) as exc:
        savepoint.rollback()
        if _is_missing_ledger_table(exc):
            return None
        raise
    else:
        savepoint.commit()
        return clip


def resolve_light_prod_location(
    db: Session,
    video_uuid: str,
    *,
    environment: str = "prod",
):
    """Resolve one clip's current, verified PROD `light` derivative location.

    Returns ``(location, None)`` when a current verified ``light`` rendition is
    ready, ``(None, "ambiguous_location")`` if verified storage is ambiguous
    (fail-closed), or ``(None, None)`` when unavailable or on a pre-D1 schema.
    Never substitutes ``hq`` for ``light`` and makes no redundant revision lookup.
    """
    from sqlalchemy.exc import OperationalError, ProgrammingError
    from app.services.derivative_publisher import MissingSourceError, resolve_canonical_source_revision

    savepoint = db.begin_nested()
    try:
        try:
            source_rev, _source_blob, _source_location = resolve_canonical_source_revision(db, video_uuid)
        except MissingSourceError:
            savepoint.commit()
            return None, None
        except ValueError:
            savepoint.commit()
            return None, None
        source_sha = source_rev.blob_sha256
        if not source_sha:
            savepoint.commit()
            return None, None
        versions = _served_transform_versions()
        rows, revisions, locations = _preload_clip_rows(
            db, video_uuid, source_sha, versions, environment
        )
        def verified_locations():
            for ver in versions:
                row = rows.get(("light", ver))
                if row is None:
                    continue
                decision = _decide_role("light", row, revisions, locations, source_rev.id)
                if decision.state == "ready":
                    yield locations.get(row.derivative_blob_sha256, (None, None))
                elif decision.reason == "ambiguous_location":
                    yield None, decision.reason

        result = _select_light_location(verified_locations())
    except (OperationalError, ProgrammingError) as exc:
        savepoint.rollback()
        if _is_missing_ledger_table(exc):
            return None, None
        raise
    else:
        savepoint.commit()
        return result


def _select_light_location(options):
    """Walk backed versions in serving order, stopping on ambiguous replicas."""
    for location, deny in options:
        if deny in ("ambiguous", "ambiguous_location"):
            return None, "ambiguous_location"
        if location is not None:
            return location, None
    return None, None


def ready_light_video_uuids(
    db: Session,
    video_uuids,
    *,
    environment: str = "prod",
) -> set[str]:
    """Bounded bulk check of which clips currently have a verified PROD `light` rendition.

    Enforces the same D5 contract as :func:`resolve_clip_derivatives`: current
    canonical original source SHA, served transform version, ``status == 'ready'``,
    backing ``derived_light`` revision, and a single verified location in the
    allowlisted bucket. Old-schema tolerant via SAVEPOINT.
    """
    from sqlalchemy import select, union_all
    from sqlalchemy.exc import OperationalError, ProgrammingError
    from app.models.media_backbone import MediaBlob, MediaBlobLocation, MediaDerivative, MediaRevision
    from app.services.derivative_publisher import TRANSCODED_SOURCE_SEMANTICS
    from app.services.matchmaking import verified_original_clause
    from app.services.media_backbone import (
        DERIVATIVE_ROLE_TO_SEMANTICS,
        TRUSTED_REPLICA_PROBE,
        derived_semantics_exclusion_clause,
        evaluate_trusted_replicas,
    )

    unique_uuids = list(dict.fromkeys(u for u in video_uuids if u))[:500]
    if not unique_uuids:
        return set()

    savepoint = db.begin_nested()
    try:
        # Canonical camera-original source per requested UUID: the same
        # filters and `id DESC` order as resolve_canonical_source_revision
        # (derived_* and the already-transcoded browser_playback proxy
        # excluded, exactly one verified PROD replica in the allowlisted
        # bucket). Each UUID rides one correlated top-one scalar probe in
        # the SELECT list (50 per statement, well under SQLite/PG
        # parameter limits), so a full 500-UUID page costs at most 10
        # source statements: each probe stops at the newest qualifying
        # revision, so per-UUID work does not grow with revision history.
        # Scalar probes keep both dialects portable -- SQLite rejects
        # column-aliased VALUES drivers and per-branch LIMIT under UNION
        # ALL. The blob existence the canonical resolver requires is
        # covered by a single batched fetch below, so the per-clip and
        # bulk lookups cannot disagree on the source.
        transcodeds = tuple(TRANSCODED_SOURCE_SEMANTICS)
        verified = verified_original_clause()
        not_derived = derived_semantics_exclusion_clause(MediaRevision.rendition_semantics)
        candidates: dict[str, str] = {}
        for offset in range(0, len(unique_uuids), 50):
            chunk = unique_uuids[offset:offset + 50]
            probes = [
                select(MediaRevision.blob_sha256)
                .where(
                    MediaRevision.video_uuid == uuid,
                    not_derived,
                    MediaRevision.rendition_semantics.notin_(transcodeds),
                    verified,
                )
                .order_by(MediaRevision.id.desc())
                .limit(1)
                .scalar_subquery()
                .label(f"u{index}")
                for index, uuid in enumerate(chunk)
            ]
            for uuid, sha in zip(chunk, db.execute(select(*probes)).one()):
                if sha is not None:
                    candidates[uuid] = sha
        if not candidates:
            savepoint.commit()
            return set()
        backed_shas = {
            row[0]
            for row in db.execute(
                select(MediaBlob.sha256).where(MediaBlob.sha256.in_(list(candidates.values())))
            ).all()
        }
        newest_rows = {uuid: sha for uuid, sha in candidates.items() if sha in backed_shas}
        if not newest_rows:
            savepoint.commit()
            return set()

        versions = _served_transform_versions()
        version_rank = {version: rank for rank, version in enumerate(versions)}
        # The (video_uuid, source_sha, role, version) unique ledger key
        # bounds this fetch to at most one row per UUID and version: no
        # window ranking over ledger history is needed.
        candidates: dict[str, list[tuple[int, str]]] = {}
        backed_keys: set[tuple[str, str]] = set()
        if newest_rows:
            ledger_rows = (
                db.query(MediaDerivative)
                .filter(
                    MediaDerivative.video_uuid.in_(list(newest_rows)),
                    MediaDerivative.role == "light",
                    MediaDerivative.transform_version.in_(versions),
                )
                .all()
            )
            wanted = {
                (row.video_uuid, row.derivative_blob_sha256)
                for row in ledger_rows
                if row.status == "ready"
                and row.source_blob_sha256 == newest_rows.get(row.video_uuid)
            }
            if wanted:
                backing = (
                    db.query(MediaRevision.video_uuid, MediaRevision.blob_sha256)
                    .filter(
                        MediaRevision.video_uuid.in_([uuid for uuid, _ in wanted]),
                        MediaRevision.blob_sha256.in_([sha for _, sha in wanted]),
                        MediaRevision.rendition_semantics == DERIVATIVE_ROLE_TO_SEMANTICS["light"],
                    )
                    .all()
                )
                # The backing proof must belong to the same clip: a
                # content-addressed SHA collision across clips must never
                # mark a clip ready from another clip's revision.
                backed_keys = {(uuid, sha) for uuid, sha in backing} & wanted
            for row in ledger_rows:
                if row.status != "ready":
                    continue
                if row.source_blob_sha256 != newest_rows.get(row.video_uuid):
                    continue
                if (row.video_uuid, row.derivative_blob_sha256) not in backed_keys:
                    continue
                candidates.setdefault(row.video_uuid, []).append(
                    (version_rank[row.transform_version], row.derivative_blob_sha256)
                )
        if not candidates:
            savepoint.commit()
            return set()

        # Each per-blob index probe is capped. Chunk set operations to stay
        # below SQLite's compound SELECT limit even on a full download page.
        shas = sorted({sha for options in candidates.values() for _, sha in options})
        by_sha: dict[str, list] = {}
        for offset in range(0, len(shas), 100):
            per_blob = [
                select(MediaBlobLocation.id)
                .where(
                    MediaBlobLocation.blob_sha256 == sha,
                    MediaBlobLocation.environment == environment,
                    MediaBlobLocation.verified.is_(True),
                )
                .order_by(MediaBlobLocation.id.asc())
                .limit(TRUSTED_REPLICA_PROBE + 1)
                .subquery()
                for sha in shas[offset:offset + 100]
            ]
            bounded_ids = union_all(*(select(sub.c.id) for sub in per_blob)).subquery()
            for location in db.query(MediaBlobLocation).filter(
                MediaBlobLocation.id.in_(select(bounded_ids.c.id)),
            ).order_by(MediaBlobLocation.id.asc()):
                by_sha.setdefault(location.blob_sha256, []).append(location)
        settings = get_settings()
        bucket = settings.media_backbone_prod_bucket if environment == "prod" else settings.media_backbone_dev_bucket
        verdict = {sha: evaluate_trusted_replicas(by_sha.get(sha, []), bucket) for sha in shas}
        ready = {
            video_uuid for video_uuid, options in candidates.items()
            if _select_light_location(verdict[sha] for _, sha in sorted(options))[0] is not None
        }
    except (OperationalError, ProgrammingError) as exc:
        savepoint.rollback()
        if _is_missing_ledger_table(exc):
            return set()
        raise
    else:
        savepoint.commit()
        return ready
