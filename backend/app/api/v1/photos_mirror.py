"""Media-worker routes that copy app-only clips back into Apple Photos."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.session_videos import require_enabled
from app.database import get_db
from app.security import verify_media_worker_key
from app.services import photos_mirror, photos_mirror_edits
from app.services.media_agents import authenticate_media_agent, require_leasing_agent

router = APIRouter(prefix="/media/photos-mirror", dependencies=[Depends(require_enabled)])


class AgentInput(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=100)


class LeaseBound(AgentInput):
    lease_token: str = Field(..., min_length=1, max_length=36)


TARGET = Field(photos_mirror.LIBRARY, pattern=photos_mirror.TARGET_RE.pattern)


class PreviewInput(AgentInput):
    offset: int = Field(0, ge=0)
    target: str = TARGET


class LeaseInput(AgentInput):
    target: str = TARGET
    updates_only: bool = False
    # Only these dives' imports: the worker recovering interrupted imports at its lot cap.
    dive_ids: Optional[list[int]] = Field(None, max_length=50)


class CompleteInput(LeaseBound):
    # None only for a shared album post not yet found in the Mac's library.
    local_uuid: Optional[str] = Field(None, min_length=36, max_length=36)
    sha256: str = Field(..., min_length=64, max_length=64)
    size_bytes: int = Field(..., gt=0)
    metadata_sha256: Optional[str] = Field(None, min_length=64, max_length=64)


class MetadataInput(LeaseBound):
    metadata_sha256: str = Field(..., min_length=64, max_length=64)


class FailInput(LeaseBound):
    error: str = Field(..., min_length=1, max_length=240)
    defer: bool = False


class CaptionEdit(BaseModel):
    local_uuid: str = Field(..., min_length=36, max_length=36)
    caption: str = Field(..., max_length=4000)
    # The caption last written or seen on that copy; None when the worker never recorded one.
    previous: Optional[str] = Field(None, max_length=4000)
    edited_at: Optional[datetime] = None


class CaptionEditsInput(AgentInput):
    edits: list[CaptionEdit] = Field(..., max_length=photos_mirror_edits.MAX_EDITS)


def _agent(db: Session, agent_id: str, api_key: dict, *, leasing: bool):
    try:
        if leasing:
            return require_leasing_agent(db, agent_id, api_key["key"])
        return authenticate_media_agent(db, agent_id, api_key["key"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.post("/preview")
def preview(payload: PreviewInput, api_key: dict = Depends(verify_media_worker_key), db: Session = Depends(get_db)):
    _agent(db, payload.agent_id, api_key, leasing=False)
    return photos_mirror.preview(db, offset=payload.offset, target=payload.target)


@router.post("/caption-edits")
def caption_edits(payload: CaptionEditsInput, api_key: dict = Depends(verify_media_worker_key),
                  db: Session = Depends(get_db)):
    _agent(db, payload.agent_id, api_key, leasing=False)
    return {"results": photos_mirror_edits.apply_edits(db, [edit.model_dump() for edit in payload.edits])}


@router.post("/lease")
def lease(payload: LeaseInput, api_key: dict = Depends(verify_media_worker_key), db: Session = Depends(get_db)):
    agent = _agent(db, payload.agent_id, api_key, leasing=True)
    return {"job": photos_mirror.lease(db, agent_id=agent.id, updates_only=payload.updates_only,
                                       dive_ids=payload.dive_ids, target=payload.target)}


@router.post("/{job_id}/complete")
def complete(job_id: int, payload: CompleteInput, api_key: dict = Depends(verify_media_worker_key),
             db: Session = Depends(get_db)):
    agent = _agent(db, payload.agent_id, api_key, leasing=False)
    return photos_mirror.complete(
        db, job_id=job_id, agent_id=agent.id, token=payload.lease_token, local_uuid=payload.local_uuid,
        sha256=payload.sha256, size_bytes=payload.size_bytes, metadata_sha256=payload.metadata_sha256,
    )


@router.post("/{job_id}/metadata")
def metadata(job_id: int, payload: MetadataInput, api_key: dict = Depends(verify_media_worker_key),
             db: Session = Depends(get_db)):
    agent = _agent(db, payload.agent_id, api_key, leasing=False)
    return photos_mirror.metadata_applied(db, job_id=job_id, agent_id=agent.id, token=payload.lease_token,
                                          metadata_sha256=payload.metadata_sha256)


@router.post("/{job_id}/fail")
def fail(job_id: int, payload: FailInput, api_key: dict = Depends(verify_media_worker_key),
         db: Session = Depends(get_db)):
    agent = _agent(db, payload.agent_id, api_key, leasing=False)
    return photos_mirror.fail(db, job_id=job_id, agent_id=agent.id, token=payload.lease_token,
                              error=payload.error, defer=payload.defer)
