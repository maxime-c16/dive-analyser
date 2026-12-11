"""Competition checklist visibility and local-time reminder planning."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, tuple_
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.calendar import (
    Calendar, CalendarAlertDelivery, CalendarEvent, CalendarWorkerState, EventOccurrence, EventResource,
    EventResourceCompletion, OccurrenceAbsenceReport, OccurrenceInterest,
)
from app.models.notification import NotificationPref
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


_CURSOR_NAME = "calendar_step_reminder_cursor"
_REMINDER_TYPE = "calendar_reminder"


def _recipient_page(db: Session, event_id: int, now: datetime, after: tuple[int, int], limit: int):
    # The interest primary key is (occurrence_id, user_id), so even skipped
    # targets advance through a stable order independent of the event timetable.
    return db.query(OccurrenceInterest.occurrence_id, OccurrenceInterest.user_id).join(
        EventOccurrence, EventOccurrence.id == OccurrenceInterest.occurrence_id
    ).outerjoin(OccurrenceAbsenceReport, and_(
        OccurrenceAbsenceReport.occurrence_id == OccurrenceInterest.occurrence_id,
        OccurrenceAbsenceReport.user_id == OccurrenceInterest.user_id,
    )).filter(
        EventOccurrence.event_id == event_id, EventOccurrence.status == "scheduled",
        EventOccurrence.window_end > now, OccurrenceInterest.state == "interested",
        OccurrenceAbsenceReport.withdrawn_at.is_not(None) | OccurrenceAbsenceReport.user_id.is_(None),
        tuple_(OccurrenceInterest.occurrence_id, OccurrenceInterest.user_id) > after,
    ).order_by(OccurrenceInterest.occurrence_id, OccurrenceInterest.user_id).limit(limit).all()


def _delivery_key(step_id: int, phase: str, anchor: datetime, uid: int) -> str:
    return f"s{step_id}:{phase}:{anchor.isoformat()}:u{uid}"


def plan(db: Session, now: datetime, batch: int, grace: timedelta, make_delivery) -> int:
    """Bound step rows, recipient rows and new deliveries independently.

    The run lease serializes planning. Commit the cursor with the deliveries so
    a rollback cannot skip recipients. A finished sweep wraps on the next run
    to pick up newly due steps/interest behind the cursor.
    """
    state = db.get(CalendarWorkerState, _CURSOR_NAME)
    if state is None:
        state = CalendarWorkerState(name=_CURSOR_NAME, last_stats={})
        db.add(state)
    step_id, oid, uid = (state.last_stats or {}).get("after", (0, 0, 0))
    cursor = (step_id, oid, uid)
    created = 0

    def finish(after: tuple[int, int, int]) -> int:
        state.last_stats = {"after": list(after)}
        return created

    candidates = db.query(EventResource, CalendarEvent).join(
        CalendarEvent, CalendarEvent.id == EventResource.event_id
    ).filter(
        CalendarEvent.status == "published", CalendarEvent.event_type == "competition",
        EventResource.deadline_kind.isnot(None),
        EventResource.id >= step_id if oid else EventResource.id > step_id,
        or_(EventResource.opens_at.between(now - grace, now),
            EventResource.due_at.between(now, now + timedelta(days=8))),
    ).order_by(EventResource.id).limit(batch).all()

    remaining = batch
    for step, event in candidates:
        ready = [(phase, at, anchor) for phase, at, anchor in moments(step, event.timezone)
                 if at <= now < at + grace and (step.due_at is None or now < step.due_at)]
        if not ready:
            cursor = (step.id, 0, 0)
            continue
        after = (oid, uid) if step.id == step_id else (0, 0)
        targets = _recipient_page(db, event.id, now, after, remaining)
        if targets:
            user_ids = {user_id for _, user_id in targets}
            users = {u.id: u for u in db.query(AppUser).filter(AppUser.id.in_(user_ids), AppUser.is_active)}
            prefs = dict(db.query(NotificationPref.user_id, NotificationPref.enabled).filter(
                NotificationPref.user_id.in_(user_ids), NotificationPref.notif_type == _REMINDER_TYPE).all())
            completed = {user_id for (user_id,) in db.query(EventResourceCompletion.user_id).filter(
                EventResourceCompletion.resource_id == step.id, EventResourceCompletion.user_id.in_(user_ids))}
            keys = {_delivery_key(step.id, phase, anchor, user_id)
                    for user_id in user_ids for phase, _, anchor in ready}
            existing = {key for (key,) in db.query(CalendarAlertDelivery.delivery_key).filter(
                CalendarAlertDelivery.delivery_key.in_(keys))}
            for occurrence_id, user_id in targets:
                user = users.get(user_id)
                pending = [(phase, at, anchor, key) for phase, at, anchor in ready
                           if (key := _delivery_key(step.id, phase, anchor, user_id)) not in existing]
                if (pending and user is not None and user_id not in completed
                        and prefs.get(user_id, notification_service.CALENDAR_DEFAULTS[_REMINDER_TYPE])
                        and visible_step(db, user, event.id, step.id) is not None
                        and access.visible_occurrences(db, user).filter(
                            EventOccurrence.id == occurrence_id).first() is not None):
                    for phase, at, anchor, key in pending:
                        if created == batch:
                            # Revisit this recipient on the next pass to plan any
                            # remaining phase; the delivery keys skip prior work.
                            return finish(cursor)
                        expires = min(at + grace, step.due_at) if step.due_at else at + grace
                        db.add(make_delivery(
                            delivery_key=key, kind="step", notif_type=_REMINDER_TYPE, user_id=user_id,
                            event_id=event.id, occurrence_id=occurrence_id, target_start=anchor,
                            details={"step_id": step.id, "phase": phase}, expires_at=expires, now=now,
                        ))
                        existing.add(key)
                        created += 1
                cursor = (step.id, occurrence_id, user_id)
        remaining -= len(targets)
        if remaining == 0:
            return finish(cursor)
        cursor = (step.id, 0, 0)
    return finish(cursor if len(candidates) == batch else (0, 0, 0))
