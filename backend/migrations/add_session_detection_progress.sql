-- Detection progress bar + time remaining (additive, idempotent).
-- Apply BEFORE merging: merges auto-deploy and the backend reads these columns.
BEGIN;

ALTER TABLE session_detection_jobs ADD COLUMN IF NOT EXISTS started_at TIMESTAMP;
ALTER TABLE session_detection_jobs ADD COLUMN IF NOT EXISTS finished_at TIMESTAMP;
ALTER TABLE session_detection_jobs ADD COLUMN IF NOT EXISTS progress REAL;
ALTER TABLE session_detection_jobs ADD COLUMN IF NOT EXISTS next_settlement_at TIMESTAMP;

CREATE INDEX IF NOT EXISTS ix_session_detection_settlement
    ON session_detection_jobs (next_settlement_at, session_video_id)
    WHERE next_settlement_at IS NOT NULL;

-- ETA sample: the 20 newest usable finished scans. Without a matching
-- partial index PostgreSQL sorts all completed jobs on every lookup.
CREATE INDEX IF NOT EXISTS ix_session_detection_eta
    ON session_detection_jobs (finished_at DESC, session_video_id ASC)
    WHERE status = 'complete' AND started_at IS NOT NULL AND finished_at IS NOT NULL;

-- Retry marker for a transient auto-detection enqueue failure (ingestion
-- commits `ready` without a job). The bounded reconciliation pass selects due
-- markers and recovers through auto_queue: no B2 listing, no re-probe, no
-- duplicate arrival notification.
ALTER TABLE session_videos ADD COLUMN IF NOT EXISTS detection_retry_at TIMESTAMP;

CREATE INDEX IF NOT EXISTS ix_session_videos_detection_retry
    ON session_videos (detection_retry_at, id)
    WHERE detection_retry_at IS NOT NULL;

COMMIT;
