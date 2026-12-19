"""Authenticated video downloads reuse existing storage; no archives or jobs."""
import asyncio
import mimetypes
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask
from sqlalchemy.orm import Session

from app.api.v1.auth import get_current_user
from app.api.v1.media import _serve_media_file
from app.api.v1.media_playback import _resolve_verified_prod_location, DENY_STORAGE_AMBIGUOUS, _secure_headers
from app.config import get_settings
from app.database import get_db
from app.models.dive import Dive
from app.services import b2_presign, legacy_media
from app.services.offload import run_to_completion
from app.services.user_access import can_user_access_video

router = APIRouter()
MAX_SHARE_BYTES = 128 * 1024 * 1024
SHARE_CHUNK_BYTES = 512 * 1024


async def _share_file(
    bucket: str,
    object_key: str,
    filename: str,
    *,
    on_opened=None,
    quality_header: str | None = None,
) -> StreamingResponse:
    """Bounded same-origin SDK stream; no signed URL enters HTTP client logs."""
    body = None
    opening = asyncio.create_task(asyncio.to_thread(b2_presign.open_get_stream, bucket, object_key))
    try:
        body, size = await run_to_completion(opening)
        if not 0 < size <= MAX_SHARE_BYTES:
            raise HTTPException(413, 'Use the normal download for this video')
        if on_opened is not None:
            await on_opened()
    except BaseException:
        # Offloading drains before propagating cancellation. Close the result
        # even when cancellation arrived while the provider was opening it.
        if body is None and opening.done() and not opening.cancelled() and opening.exception() is None:
            body = opening.result()[0]
        if body is not None:
            body.close()
        raise

    async def content():
        received = 0
        try:
            while True:
                chunk = await run_to_completion(asyncio.to_thread(body.read, SHARE_CHUNK_BYTES))
                if not chunk:
                    break
                received += len(chunk)
                if received > MAX_SHARE_BYTES:
                    raise RuntimeError('Video exceeds sharing limit')
                yield chunk
        finally:
            body.close()

    headers = {
        'Content-Length': str(size),
        'Content-Disposition': f'attachment; filename="{filename}"',
    }
    if quality_header:
        headers['X-Download-Quality'] = quality_header
    response = StreamingResponse(
        content(),
        media_type=mimetypes.guess_type(filename)[0] or 'video/mp4',
        headers=headers,
        background=BackgroundTask(body.close),
    )
    _secure_headers(response)
    return response


def download_filename(dive: Dive, suffix: str = '.mp4') -> str:
    # Keep names safe for HTTP headers and recognizable across batch downloads.
    suffix = suffix.lower() if suffix.lower() in {'.mp4', '.mov', '.m4v', '.webm'} else '.mp4'
    date = dive.dive_datetime.strftime('%Y-%m-%d') if dive.dive_datetime else 'clip'
    return f'dive-{date}-{dive.id}{suffix}'


def _resolve_light_prod_location(db: Session, video_uuid: str):
    """Resolve a verified durable `light` MP4 derivative when ready."""
    from app.services.derivative_read import resolve_light_prod_location

    loc, deny = resolve_light_prod_location(db, video_uuid)
    if deny == 'ambiguous_location':
        return None, DENY_STORAGE_AMBIGUOUS
    return loc, None


def _resolve_download_plan(
    db: Session,
    user,
    dive_id: int,
    quality: Literal['original', 'light'],
    b2_enabled: bool,
) -> dict:
    """Authorize and resolve storage in a bounded sync helper, then release the DB transaction."""
    from app.services.media_backbone import newest_original_revision

    dive = db.query(Dive).filter(Dive.id == dive_id).first()
    if not dive or not dive.video_uuid or not can_user_access_video(db, user, dive.video_uuid).allowed:
        raise HTTPException(404, 'Video unavailable')
    video_uuid = dive.video_uuid
    dive_meta = SimpleNamespace(id=dive.id, dive_datetime=dive.dive_datetime)
    revision = newest_original_revision(db, video_uuid)
    is_browser_original = bool(revision and revision.rendition_semantics == 'browser_original')
    source = None
    location = None
    using_light_derivative = False
    if quality == 'light' and b2_enabled:
        light_loc, light_reason = _resolve_light_prod_location(db, video_uuid)
        if light_reason == DENY_STORAGE_AMBIGUOUS:
            raise HTTPException(404, 'Video unavailable')
        if light_loc is not None:
            location = light_loc
            using_light_derivative = True
    if location is None and revision and b2_enabled:
        location, reason = _resolve_verified_prod_location(db, revision)
        if reason == DENY_STORAGE_AMBIGUOUS:
            raise HTTPException(404, 'Video unavailable')
    # Browser uploads store untyped raw sources under extensionless keys.
    # Only serve their existing MP4; missing preparation is not a reason to
    # mislabel an arbitrary original as MP4 or send it to the Photos sheet.
    if not using_light_derivative and is_browser_original:
        source = legacy_media.resolve_legacy_media_source(db, SimpleNamespace(video_uuid=video_uuid))
        if not source or source[1] != 'video/mp4' or Path(source[0]).suffix.lower() != '.mp4':
            raise HTTPException(404, 'Prepared video unavailable')
    loc_snap = (
        SimpleNamespace(id=location.id, bucket=location.bucket, object_key=location.object_key)
        if location is not None
        else None
    )
    # Release the DB transaction/connection before provider network I/O or streaming.
    db.rollback()
    return {
        'video_uuid': video_uuid,
        'dive_meta': dive_meta,
        'is_browser_original': is_browser_original,
        'source': source,
        'location': loc_snap,
        'using_light_derivative': using_light_derivative,
    }


def _revalidate_download_access(
    db: Session,
    request: Request,
    dive_id: int,
    expected_identity: tuple,
    quality: Literal['original', 'light'],
    b2_enabled: bool,
    current_user=get_current_user,
) -> None:
    """Re-verify the caller's credential, dive access, and exact storage identity after provider I/O."""
    try:
        fresh_user = current_user(request, db)
        fresh = _resolve_download_plan(db, fresh_user, dive_id, quality, b2_enabled)
        loc = fresh['location']
        actual_identity = (
            (fresh['video_uuid'], loc.id, loc.bucket, loc.object_key, fresh['using_light_derivative'])
            if loc is not None
            else None
        )
        if actual_identity != expected_identity:
            raise HTTPException(404, 'Video unavailable')
    finally:
        db.rollback()


def _resolve_legacy_fallback(
    db: Session,
    video_uuid: str,
    is_browser_original: bool,
    recheck: tuple[Request, int] | None = None,
    current_user=get_current_user,
):
    try:
        if recheck is not None:
            # The provider round trip took time: the session and the dive's
            # media must still be the ones authorized before serving bytes.
            request, dive_id = recheck
            fresh = _resolve_download_plan(db, current_user(request, db), dive_id, 'original', False)
            if fresh['video_uuid'] != video_uuid:
                raise HTTPException(404, 'Video unavailable')
        source = legacy_media.resolve_legacy_media_source(db, SimpleNamespace(video_uuid=video_uuid))
        if is_browser_original and source and (
            source[1] != 'video/mp4' or Path(source[0]).suffix.lower() != '.mp4'
        ):
            raise HTTPException(404, 'Prepared video unavailable')
        return source
    finally:
        db.rollback()


@router.get('/dives/{dive_id}/download')
async def download_clip(
    dive_id: int,
    request: Request,
    for_share: bool = Query(default=False),
    quality: Literal['original', 'light'] = Query(default='original'),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    return await serve_download(dive_id, request, for_share=for_share, quality=quality, db=db, user=user)


async def serve_download(
    dive_id: int,
    request: Request,
    *,
    for_share: bool,
    quality: Literal['original', 'light'],
    db: Session,
    user,
    current_user=get_current_user,
):
    """`current_user(request, db)` re-resolves the caller after slow provider I/O."""
    b2_enabled = bool(get_settings().b2_playback_canary_enabled)
    plan = await run_to_completion(asyncio.to_thread(_resolve_download_plan, db, user, dive_id, quality, b2_enabled))
    video_uuid = plan['video_uuid']
    dive_meta = plan['dive_meta']
    is_browser_original = plan['is_browser_original']
    source = plan['source']
    location = plan['location']
    using_light_derivative = plan['using_light_derivative']
    provider_failed = False
    served_quality = 'light' if using_light_derivative else 'original'

    if location and source is None:
        bucket = location.bucket
        object_key = location.object_key
        location_id = location.id
        filename = download_filename(dive_meta, '.mp4' if using_light_derivative else Path(object_key).suffix)
        expected_identity = (video_uuid, location_id, bucket, object_key, using_light_derivative)
        try:
            if for_share:
                async def _recheck_after_open():
                    await run_to_completion(asyncio.to_thread(
                        _revalidate_download_access, db, request, dive_id, expected_identity, quality, b2_enabled,
                        current_user,
                    ))
                return await _share_file(
                    bucket, object_key, filename,
                    on_opened=_recheck_after_open,
                    quality_header=served_quality,
                )
            if not b2_presign.head_is_cached(bucket, object_key):
                await run_to_completion(asyncio.to_thread(b2_presign.head_object, bucket=bucket, object_key=object_key))
                await run_to_completion(asyncio.to_thread(
                    _revalidate_download_access, db, request, dive_id, expected_identity, quality, b2_enabled,
                    current_user,
                ))
            signed = b2_presign.presign_get(
                bucket=bucket, object_key=object_key,
                ttl_seconds=b2_presign.MAX_TTL_SECONDS,
                storage_location_id=location_id,
                download_filename=filename,
            )
            response = RedirectResponse(signed.url, status_code=302)
            response.headers['X-Download-Quality'] = served_quality
            _secure_headers(response)
            return response
        except b2_presign.PresignUnavailable:
            provider_failed = True
    if source is None:
        source = await run_to_completion(asyncio.to_thread(
            _resolve_legacy_fallback, db, video_uuid, is_browser_original,
            (request, dive_id) if provider_failed else None, current_user,
        ))
    if not source:
        raise HTTPException(503 if provider_failed else 404, 'Video unavailable')
    path, content_type = source
    filename = download_filename(dive_meta, Path(path).suffix)
    if for_share and Path(path).stat().st_size > MAX_SHARE_BYTES:
        raise HTTPException(413, 'Use the normal download for this video')
    response = _serve_media_file(Path(path), content_type, request)
    response.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.headers['X-Download-Quality'] = 'original'
    _secure_headers(response)
    return response
