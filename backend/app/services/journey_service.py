"""Journey service for automatic milestone detection after video sync."""

import asyncio
import logging
from typing import List, Dict
from datetime import datetime
from sqlalchemy.orm import Session
from sqlalchemy import select

from app.models.dive import Dive
from app.models.journey import Journey, JourneyMilestone
from app.services.milestones import MilestoneDetector, DiveAttempt
from app.services.audit_log import get_audit_logger

logger = logging.getLogger(__name__)
audit_logger = get_audit_logger()


class JourneyService:
    """Service for Journey updates triggered by video sync."""

    async def sync_after_video_upload(self, db: Session, dive_ids: List[int] = None) -> dict:
        """Process Journey updates after video sync.

        Called after successful sync to update Journey with new dives and detect milestones.

        Args:
            db: Database session
            dive_ids: List of newly synced dive IDs. If None, detects all dives since last sync.

        Returns:
            Dictionary with processing results:
            {
                'processed_journeys': int,
                'milestones_detected': int,
                'success': bool,
                'error': Optional[str]
            }
        """
        try:
            # Get Journey records to update
            journeys = db.execute(select(Journey)).scalars().all()

            if not journeys:
                logger.debug("No journeys found to update")
                return {
                    'processed_journeys': 0,
                    'milestones_detected': 0,
                    'success': True,
                    'error': None
                }

            total_journeys = 0
            total_milestones = 0

            # Process each Journey
            for journey in journeys:
                try:
                    milestones_count = await self._update_journey(db, journey, dive_ids)
                    total_journeys += 1
                    total_milestones += milestones_count
                except Exception as e:
                    logger.error(f"Error updating Journey {journey.id}: {e}")
                    # Continue processing other journeys

            logger.info(
                f"Journey processing complete: {total_journeys} journeys, "
                f"{total_milestones} milestones detected"
            )

            return {
                'processed_journeys': total_journeys,
                'milestones_detected': total_milestones,
                'success': True,
                'error': None
            }

        except Exception as e:
            logger.error(f"Error in sync_after_video_upload: {e}")
            return {
                'processed_journeys': 0,
                'milestones_detected': 0,
                'success': False,
                'error': str(e)
            }

    async def _update_journey(self, db: Session, journey: Journey, dive_ids: List[int] = None) -> int:
        """Update a single Journey with new dives.

        Args:
            db: Database session
            journey: Journey record to update
            dive_ids: Specific dive IDs to process. If None, process all.

        Returns:
            Count of milestones detected
        """
        # Load all dives for this journey (or specific ones if provided)
        if dive_ids:
            dives = db.execute(
                select(Dive).where(Dive.id.in_(dive_ids))
            ).scalars().all()
        else:
            # Get all dives in the database (Journey spans all dives)
            dives = db.execute(select(Dive)).scalars().all()

        if not dives:
            return 0

        # Convert Dive records to DiveAttempt objects for milestone detection
        dive_attempts = [self._dive_to_attempt(dive) for dive in dives]

        # Detect milestones
        detector = MilestoneDetector(dive_attempts)
        milestones = detector.detect_all()

        # Store milestones in database
        new_milestones_count = 0
        for milestone in milestones:
            # Check if milestone already exists
            existing = db.execute(
                select(JourneyMilestone).where(
                    (JourneyMilestone.journey_id == journey.id) &
                    (JourneyMilestone.type == milestone.type.value) &
                    (JourneyMilestone.dive_code == milestone.dive_code)
                )
            ).scalar_one_or_none()

            if not existing:
                # Create new milestone record
                journey_milestone = JourneyMilestone(
                    journey_id=journey.id,
                    type=milestone.type.value,
                    dive_code=milestone.dive_code,
                    height=milestone.height,
                    detected_date=datetime.utcnow(),
                    occurrence_date=milestone.date,
                    title=milestone.title,
                    narrative=milestone.narrative,
                    attempts_before=milestone.attempts_before,
                    failures_before=milestone.failures_before,
                    days_since_last=milestone.days_since_last,
                    streak_length=milestone.streak_length,
                    emoji=milestone.emoji,
                    significance=milestone.significance,
                    dive_uuid=milestone.dive_uuid,
                    # Store phase information
                    phase1_performance=milestone.phase1_performance,
                    phase2_performance=milestone.phase2_performance,
                    phase_insight=milestone.phase_insight,
                )
                db.add(journey_milestone)
                new_milestones_count += 1

        # Commit all new milestones
        if new_milestones_count > 0:
            db.commit()
            logger.info(
                f"Detected {new_milestones_count} milestones for Journey {journey.id}"
            )
            await _notify_milestone_owners(db, dive_ids, new_milestones_count)

        return new_milestones_count

    @staticmethod
    def _dive_to_attempt(dive: Dive) -> DiveAttempt:
        """Convert Dive model to DiveAttempt for milestone detection.

        Args:
            dive: Dive database record

        Returns:
            DiveAttempt object ready for milestone detection
        """
        return DiveAttempt(
            uuid=dive.video_uuid,
            dive_code=dive.dive_code,
            height=dive.height,
            performance=dive.performance,  # Use composite performance
            date=dive.dive_datetime,
            is_sync=dive.is_sync,
            is_smack=dive.is_smack,
            phase1_performance=dive.phase1_performance,
            phase2_performance=dive.phase2_performance,
        )

    async def process_new_dives(self, dive_ids: List[int], db: Session) -> None:
        """Background task to process new dives for Journey updates.

        This is called from sync endpoints as a background task.

        Args:
            dive_ids: List of newly created dive IDs
            db: Database session
        """
        try:
            result = await self.sync_after_video_upload(db, dive_ids)

            if result['success']:
                logger.info(
                    f"Background Journey processing: {result['processed_journeys']} journeys, "
                    f"{result['milestones_detected']} milestones"
                )
            else:
                logger.error(
                    f"Background Journey processing failed: {result['error']}"
                )
        except Exception as e:
            logger.error(f"Error in background Journey processing: {e}")


async def _notify_milestone_owners(db: Session, dive_ids, new_milestones_count: int) -> None:
    """Durable milestone inbox rows for the owners of the triggering dives.

    A notification failure must never fail milestone persistence.

    Push execution context (PR77 review): callers
    (_update_journey / batch_detect_milestones via process_new_dives) are
    async and run as Starlette background tasks ON the single uvicorn
    event loop — blocking pywebpush must never run inline here. Inbox
    stays synchronous (defer_push=True, same commit as before); the push
    fan-out is offloaded with `await asyncio.to_thread(
    fanout_in_background, ids)` so the event loop stays free while the
    worker thread does the bounded chunked work with its own fresh
    SessionLocal. Sync-only callers (tests) should `asyncio.run()` this
    helper — inbox behavior is unchanged.
    """
    try:
        if not dive_ids or new_milestones_count <= 0:
            return
        from app.services import notification_service

        rows = (
            db.query(Dive.id, Dive.diver_id)
            .filter(Dive.id.in_(list(dive_ids)[:500]))
            .limit(500)
            .all()
        )
        by_diver: Dict[int, List[int]] = {}
        for did, diver_id in rows:
            if diver_id is None:
                continue
            by_diver.setdefault(diver_id, []).append(did)
        all_ids: List[int] = []
        for diver_id, ids in by_diver.items():
            created = notification_service.notify_owners_for_diver(
                db,
                diver_id=diver_id,
                exclude_user_id=None,
                type="milestone",
                title="New milestone",
                body=(
                    f"{new_milestones_count} new milestones detected"
                    if new_milestones_count > 1
                    else "A new milestone was detected"
                ),
                dive_id=ids[0] if len(ids) == 1 else None,
                defer_push=True,
            )
            for row in created or []:
                rid = getattr(row, "id", None)
                if rid is not None:
                    all_ids.append(int(rid))
        if not all_ids:
            return
        await asyncio.to_thread(
            notification_service.fanout_in_background, all_ids
        )
    except Exception:
        logger.exception("milestone notification failed")
        try:
            db.rollback()
        except Exception:
            pass
