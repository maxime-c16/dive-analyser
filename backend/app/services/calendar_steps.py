"""Competition checklist visibility and local-time reminder planning."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.calendar import (
    Calendar, CalendarAlertDelivery, CalendarEvent, EventOccurrence, EventResource,
    EventResourceCompletion, OccurrenceAbsenceReport, OccurrenceInterest,
)
from app.models.user_auth import AppUser
from app.services import calendar_access as access, notification_service


def visible_step(db: Session, user: AppUser, event_id: int, step_id: int):
    return db.query(EventResource).join(CalendarEvent, CalendarEvent.id == EventResource.event_id).join(
        Calendar, Calendar.id == CalendarEvent.calendar_id
    ).filter(
        EventResource.id == step_id, EventResource.event_id == event_id, EventResource.deadline_kind.isnot(None),
        CalendarEvent.event_type == "competition", access.event_visible_clause(user, include_openings=False),
        access.resource_visible_clause(user),
    ).one_or_none()


def moments(step: EventResource, zone_name: str):
    """Yield (phase, send time, authoritative anchor), all naive UTC."""
    if step.opens_at is not None:
        yield "open", step.opens_at, step.opens_at
    if step.due_at is not None:
        zone = ZoneInfo(zone_name)
        local_day = step.due_at.replace(tzinfo=timezone.utc).astimezone(zone).date()
        hour = get_settings().calendar_reminder_hour
        for offset in (7, 1):
            local_at = datetime.combine(local_day - timedelta(days=offset), time(hour), tzinfo=zone)
            yield f"d{offset}", local_at.astimezone(timezone.utc).replace(tzinfo=None), step.due_at


def eligible(db: Session, user_id: int, occurrence_id: int) -> bool:
    interest = db.get(OccurrenceInterest, (occurrence_id, user_id))
    absence = db.get(OccurrenceAbsenceReport, (occurrence_id, user_id))
    return interest is not None and interest.state == "interested" and (
        absence is None or absence.withdrawn_at is not None
    )


def plan(db: Session, now: datetime, batch: int, grace: timedelta, make_delivery) -> int:
    candidates = db.query(EventResource, CalendarEvent).join(
        CalendarEvent, CalendarEvent.id == EventResource.event_id
    ).filter(
        CalendarEvent.status == "published", CalendarEvent.event_type == "competition",
        EventResource.deadline_kind.isnot(None),
        or_(EventResource.opens_at.between(now - grace, now),
            EventResource.due_at.between(now, now + timedelta(days=8))),
    ).order_by(EventResource.id).yield_per(100)
    created = 0
    for step, event in candidates:
        ready = [(phase, at, anchor) for phase, at, anchor in moments(step, event.timezone)
                 if at <= now < at + grace and (step.due_at is None or now < step.due_at)]
        if not ready:
            continue
        targets = db.query(OccurrenceInterest.user_id, EventOccurrence.id).join(
            EventOccurrence, EventOccurrence.id == OccurrenceInterest.occurrence_id
        ).outerjoin(OccurrenceAbsenceReport, and_(
            OccurrenceAbsenceReport.occurrence_id == EventOccurrence.id,
            OccurrenceAbsenceReport.user_id == OccurrenceInterest.user_id,
        )).filter(
            EventOccurrence.event_id == event.id, EventOccurrence.status == "scheduled",
            EventOccurrence.window_end > now, OccurrenceInterest.state == "interested",
            OccurrenceAbsenceReport.withdrawn_at.is_not(None) | OccurrenceAbsenceReport.user_id.is_(None)
        ).order_by(EventOccurrence.window_start, EventOccurrence.id, OccurrenceInterest.user_id)
        seen = set()
        for uid, oid in targets.yield_per(100):
            if uid in seen:
                continue
            user = db.get(AppUser, uid)
            if (user is None or not user.is_active or not notification_service.is_enabled(db, uid, "calendar_reminder")
                    or db.get(EventResourceCompletion, (step.id, uid))
                    or visible_step(db, user, event.id, step.id) is None
                    or access.visible_occurrences(db, user).filter(EventOccurrence.id == oid).first() is None):
                continue
            seen.add(uid)
            for phase, at, anchor in ready:
                key = f"s{step.id}:{phase}:{anchor.isoformat()}:u{uid}"
                if db.query(CalendarAlertDelivery.id).filter_by(delivery_key=key).first() is not None:
                    continue
                expires = min(at + grace, step.due_at) if step.due_at else at + grace
                db.add(make_delivery(
                    delivery_key=key, kind="step", notif_type="calendar_reminder", user_id=uid,
                    event_id=event.id, occurrence_id=oid, target_start=anchor,
                    details={"step_id": step.id, "phase": phase}, expires_at=expires, now=now,
                ))
                created += 1
                if created >= batch:
                    return created
    return created
