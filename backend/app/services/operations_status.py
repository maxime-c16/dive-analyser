"""Read-only operational snapshot for the LAN/WireGuard admin workspace."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.media import MediaAgent, MediaCacheEntry, MediaJob
from app.models.media_catalog import MediaCatalogRun
from app.services.media_agents import public_agent_status
from app.services.media_catalog import catalog_summary
from app.services.representative_media import representative_coverage


ACTIVE_JOB_STATUSES = {"claimed", "materializing", "exporting", "transcoding", "uploading", "verifying"}
QUEUED_JOB_STATUSES = ACTIVE_JOB_STATUSES | {"queued", "waiting_for_mac"}
AGENT_STALE_AFTER = timedelta(minutes=5)


def _latest_run(db: Session, model):
    return db.execute(select(model).order_by(model.created_at.desc()).limit(1)).scalar_one_or_none()


def _run_summary(run, fields: tuple[str, ...]) -> dict | None:
    if not run:
        return None
    return {field: getattr(run, field) for field in fields}


def _queue_workflows(db: Session, now: datetime) -> list[dict]:
    """Expose live queue-backed work without pretending it has a run record.

    Grouping the live request reasons lets new job types appear without
    dashboard-specific code.
    """
    rows = db.execute(
        select(
            MediaJob.request_reason,
            MediaJob.status,
            func.count(),
            func.max(MediaJob.updated_at),
        )
        .where(
            MediaJob.request_reason.is_not(None),
            MediaJob.created_at >= now - timedelta(days=7),
        )
        .group_by(MediaJob.request_reason, MediaJob.status)
    ).all()

    grouped: dict[str, dict] = {}
    for request_reason, status, count, updated_at in rows:
        entry = grouped.setdefault(
            request_reason,
            {
                "kind": f"queue:{request_reason}",
                "label": request_reason.replace("_", " ").title(),
                "id": f"queue:{request_reason}",
                "status": "complete",
                "total_items": 0,
                "completed_items": 0,
                "ready_items": 0,
                "unavailable_items": 0,
                "skipped_items": 0,
                "queued_items": 0,
                "active_items": 0,
                "pause_reason": None,
                "last_error": None,
                "updated_at": updated_at,
            },
        )
        entry["total_items"] += count
        entry["updated_at"] = max(filter(None, (entry["updated_at"], updated_at)), default=None)
        if status == "ready":
            entry["ready_items"] += count
            entry["completed_items"] += count
        elif status in {"unavailable", "failed"}:
            entry["unavailable_items"] += count
            entry["completed_items"] += count
        elif status == "skipped_cached":
            entry["skipped_items"] += count
            entry["completed_items"] += count
        elif status in ACTIVE_JOB_STATUSES:
            entry["active_items"] += count
            entry["status"] = "running"
        elif status in {"queued", "waiting_for_mac"}:
            entry["queued_items"] += count
            entry["status"] = "running"

    # Only live queue sources belong in Active work. Completed historical job
    # reasons remain available through their durable run records and audit data.
    return [workflow for workflow in grouped.values() if workflow["status"] == "running"]


def build_operations_status(db: Session) -> dict:
    """Return a bounded, non-mutating application and media dependency snapshot."""
    now = datetime.utcnow()
    agents = []
    for agent in db.execute(select(MediaAgent).order_by(MediaAgent.id)).scalars():
        data = public_agent_status(agent)
        data["heartbeat_state"] = (
            "never_seen" if not agent.last_seen_at
            else "stale" if now - agent.last_seen_at > AGENT_STALE_AFTER
            else "current"
        )
        agents.append(data)

    cache_rows = db.execute(
        select(MediaCacheEntry.rendition, MediaCacheEntry.status, func.count(), func.coalesce(func.sum(MediaCacheEntry.size_bytes), 0))
        .group_by(MediaCacheEntry.rendition, MediaCacheEntry.status)
        .order_by(MediaCacheEntry.rendition, MediaCacheEntry.status)
    ).all()
    cache = [
        {"rendition": rendition, "status": status, "count": count, "bytes": int(size_bytes or 0)}
        for rendition, status, count, size_bytes in cache_rows
    ]

    job_rows = db.execute(
        select(MediaJob.status, func.count()).group_by(MediaJob.status).order_by(MediaJob.status)
    ).all()
    job_rendition_rows = db.execute(
        select(MediaJob.rendition, MediaJob.status, func.count())
        .group_by(MediaJob.rendition, MediaJob.status)
        .order_by(MediaJob.rendition, MediaJob.status)
    ).all()
    active_jobs = db.execute(
        select(MediaJob.id, MediaJob.rendition, MediaJob.status, MediaJob.claimed_by, MediaJob.progress, MediaJob.updated_at)
        .where(MediaJob.status.in_(ACTIVE_JOB_STATUSES))
        .order_by(MediaJob.updated_at.desc())
        .limit(10)
    ).all()

    latest_catalog = _latest_run(db, MediaCatalogRun)
    settings = get_settings()

    return {
        "generated_at": now,
        "read_only": True,
        "application": {
            "status": "ok",
            "api_title": settings.api_title,
            "api_version": settings.api_version,
            "personal_dive_value_enabled": settings.personal_dive_value_enabled,
        },
        "dependencies": {
            "database": "ok",
            "media_agents": "ok" if agents else "not_registered",
            "active_media_jobs": len(active_jobs),
        },
        "agents": agents,
        "media": {
            "cache": cache,
            "jobs_by_status": {status: count for status, count in job_rows},
            "jobs_by_rendition": [
                {"rendition": rendition, "status": status, "count": count}
                for rendition, status, count in job_rendition_rows
            ],
            "active_jobs": [
                {
                    "id": job_id,
                    "rendition": rendition,
                    "status": status,
                    "claimed_by": claimed_by,
                    "progress": progress,
                    "updated_at": updated_at,
                }
                for job_id, rendition, status, claimed_by, progress, updated_at in active_jobs
            ],
        },
        "catalog": {
            "summary": catalog_summary(db),
            "latest_catalog_run": _run_summary(latest_catalog, (
                "id", "status", "catalog_revision", "checkpoint", "observed_count", "eligible_count",
                "excluded_count", "error_count", "pause_reason", "last_error", "started_at", "completed_at", "updated_at",
            )),
        },
        "workflows": _queue_workflows(db, now),
        "representatives": representative_coverage(db, diver_scope="self")["summary"],
    }
