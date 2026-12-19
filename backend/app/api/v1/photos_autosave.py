"""Save my dives to Photos: the setting, the clips waiting, the Shortcut link.

Browser routes use the session cookie. `/photos-autosave/shortcut/{token}/…`
routes are called by the iPhone Shortcut: the personal link is the
credential (resolved in `member_access_context`), and they only list,
download and acknowledge that member's own pending clips.
"""
import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.auth import get_current_user
from app.api.v1.clip_downloads import (
    _resolve_download_plan,
    _resolve_legacy_fallback,
    download_filename,
    serve_download,
)
from app.api.v1.dive_sharing import same_origin, secure_headers
from app.config import get_settings
from app.database import get_db
from app.models.user_auth import AppUser
from app.services import photos_autosave
from app.services.dive_access import PHOTOS_SHORTCUT_PREFIX
from app.services.offload import run_to_completion

router = APIRouter()
# One share sheet: a training session's clips at once.
PENDING_PAGE = 50
# One Shortcut run: enough for a training session, short enough to finish
# while a personal automation runs.
SHORTCUT_PAGE = 25
# Clips looked through to fill a page, so clips still being prepared do not
# hide the newer ones behind them. Bounded on purpose: each one costs a
# download-plan lookup, and a page usually fills within the first few.
# Hundreds of clips that never become ready would mean lost files, not a
# backlog; they are left for an operator.
SCAN = 200


def _ready(db: Session) -> None:
    if not photos_autosave.schema_ready(db):
        raise HTTPException(404, 'Not found')


def _base_url(request: Request) -> str:
    configured = get_settings().app_public_url.strip().rstrip('/')
    if configured:
        return configured
    return f"https://{request.headers.get('host') or request.url.netloc}"


def _state(db: Session, user: AppUser) -> dict:
    row = photos_autosave.settings_for(db, user.id)
    enabled, _ = photos_autosave.effective(db, user.id)
    _, count = photos_autosave.pending(db, user.id, limit=0)
    return {
        'available': True,
        'enabled': enabled,
        'pending': count,
        'shortcut': {
            'linked': bool(row and row.token_hash),
            'created_at': row.token_created_at.isoformat() + 'Z' if row and row.token_created_at else None,
            'last_used_at': row.token_last_used_at.isoformat() + 'Z' if row and row.token_last_used_at else None,
        },
    }


@router.get('/photos-autosave')
def get_state(db: Session = Depends(get_db), user: AppUser = Depends(get_current_user)):
    if not photos_autosave.schema_ready(db):
        return {'available': False, 'enabled': False, 'pending': 0, 'shortcut': {'linked': False}}
    return _state(db, user)


class EnabledBody(BaseModel):
    enabled: bool


@router.put('/photos-autosave', dependencies=[Depends(same_origin)])
def set_state(payload: EnabledBody, db: Session = Depends(get_db), user: AppUser = Depends(get_current_user)):
    _ready(db)
    photos_autosave.set_enabled(db, user.id, payload.enabled)
    db.commit()
    return _state(db, user)


@router.get('/photos-autosave/pending')
def list_pending(
    limit: int = Query(default=PENDING_PAGE, ge=1, le=PENDING_PAGE),
    db: Session = Depends(get_db),
    user: AppUser = Depends(get_current_user),
):
    _ready(db)
    dives, count = photos_autosave.pending(db, user.id, limit=SCAN)
    ready = _ready_dives(db, user, dives, limit)
    return {
        'pending': count,
        'clips': [{'id': d.id, 'name': download_filename(d), 'url': f'/api/v1/dives/{d.id}/download'} for d in ready],
    }


class SavedBody(BaseModel):
    dive_ids: list[int] = Field(min_length=1, max_length=PENDING_PAGE)


@router.post('/photos-autosave/saved', dependencies=[Depends(same_origin)])
def report_saved(payload: SavedBody, db: Session = Depends(get_db), user: AppUser = Depends(get_current_user)):
    _ready(db)
    saved = photos_autosave.mark_saved(db, user.id, payload.dive_ids, 'app')
    db.commit()
    return {'saved': saved, **_state(db, user)}


@router.post('/photos-autosave/shortcut-link', dependencies=[Depends(same_origin)])
def create_link(request: Request, db: Session = Depends(get_db), user: AppUser = Depends(get_current_user)):
    """Shown once: only a hash is stored, and the previous link stops working."""
    _ready(db)
    raw = photos_autosave.create_link_token(db, user.id)
    db.commit()
    return {'url': f'{_base_url(request)}{PHOTOS_SHORTCUT_PREFIX}{raw}', **_state(db, user)}


@router.delete('/photos-autosave/shortcut-link', dependencies=[Depends(same_origin)])
def delete_link(db: Session = Depends(get_db), user: AppUser = Depends(get_current_user)):
    _ready(db)
    photos_autosave.revoke_link_token(db, user.id)
    db.commit()
    return _state(db, user)


# --- Called by the iPhone Shortcut -------------------------------------------------


def _link_user(request: Request, token: str, db: Session) -> AppUser:
    if getattr(request.state, 'photos_autosave', None) is not None and getattr(request.state, 'member_user', None):
        return request.state.member_user
    resolved = photos_autosave.resolve_link_token(db, token)
    if resolved is None:
        raise HTTPException(404, 'Not found')
    return resolved[1]


def _downloadable(db: Session, user: AppUser, dive_id: int) -> bool:
    """Skip clips whose video is not ready: a failed download stops the Shortcut."""
    try:
        plan = _resolve_download_plan(db, user, dive_id, 'original', bool(get_settings().b2_playback_canary_enabled))
        if plan['location'] is None and plan['source'] is None:
            return bool(_resolve_legacy_fallback(db, plan['video_uuid'], plan['is_browser_original']))
        return True
    except HTTPException:
        return False


def _ready_dives(db: Session, user: AppUser, dives: list, limit: int) -> list:
    ready = []
    for dive in dives:
        if len(ready) >= limit:
            break
        if _downloadable(db, user, dive.id):
            ready.append(dive)
    return ready


@router.get('/photos-autosave/shortcut/{token}')
def shortcut_feed(token: str, request: Request, db: Session = Depends(get_db)):
    user = _link_user(request, token, db)
    dives, _ = photos_autosave.pending(db, user.id, limit=SCAN)
    base = f'{_base_url(request)}{PHOTOS_SHORTCUT_PREFIX}{token}/clips'
    clips = [
        {'id': d.id, 'url': f'{base}/{d.id}', 'done_url': f'{base}/{d.id}/saved'}
        for d in _ready_dives(db, user, dives, SHORTCUT_PAGE)
    ]
    response = JSONResponse({'clips': clips})
    secure_headers(response)
    return response


@router.get('/photos-autosave/shortcut/{token}/clips/{dive_id}')
async def shortcut_clip(
    token: str,
    dive_id: int,
    request: Request,
    quality: Literal['original', 'light'] = Query(default='original'),
    db: Session = Depends(get_db),
):
    def authorize():
        user = _link_user(request, token, db)
        if not photos_autosave.is_pending(db, user.id, dive_id):
            raise HTTPException(404, 'Video unavailable')
        return user

    def recheck(fresh_request: Request, fresh_db: Session) -> AppUser:
        resolved = photos_autosave.resolve_link_token(fresh_db, token)
        if resolved is None:
            raise HTTPException(404, 'Video unavailable')
        return resolved[1]

    user = await run_to_completion(asyncio.to_thread(authorize))
    return await serve_download(
        dive_id, request, for_share=False, quality=quality, db=db, user=user, current_user=recheck,
    )


@router.post('/photos-autosave/shortcut/{token}/clips/{dive_id}/saved')
def shortcut_saved(token: str, dive_id: int, request: Request, db: Session = Depends(get_db)):
    user = _link_user(request, token, db)
    saved = photos_autosave.mark_saved(db, user.id, [dive_id], 'shortcut')
    db.commit()
    return {'saved': saved}
