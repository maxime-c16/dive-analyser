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

COMMIT;
