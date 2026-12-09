-- Apply before deploying the backend. Idempotent, additive.
-- Kept triage clips can be sent to their diver before the coach details them:
-- the diver sees the clip and fills in code and height; the rating stays with
-- the coach. A clip stays a triage candidate until it is published as a dive.
ALTER TABLE session_clip_candidates ADD COLUMN IF NOT EXISTS shared_with_diver_at TIMESTAMP NULL;
ALTER TABLE session_clip_candidates ADD COLUMN IF NOT EXISTS shared_by_user_id INTEGER NULL
    REFERENCES app_users(id) ON DELETE SET NULL;
ALTER TABLE session_clip_candidates ADD COLUMN IF NOT EXISTS diver_details_at TIMESTAMP NULL;
ALTER TABLE session_clip_candidates ADD COLUMN IF NOT EXISTS diver_details_by_user_id INTEGER NULL
    REFERENCES app_users(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_session_clip_candidates_shared
    ON session_clip_candidates (diver_id, shared_with_diver_at)
    WHERE shared_with_diver_at IS NOT NULL AND dive_id IS NULL;

-- A clip its diver saved becomes a dive before the coach rates it.
-- The CHECK constraints on these columns already accept NULL.
ALTER TABLE dives ALTER COLUMN performance DROP NOT NULL;
ALTER TABLE dives ALTER COLUMN performance_numeric DROP NOT NULL;
