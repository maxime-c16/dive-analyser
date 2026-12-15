-- Apply by hand AFTER the backend without the Judge Room is live.
-- Destructive and idempotent. Dump the three tables first (see REPO_WORKFLOW.md).
BEGIN;
DROP TABLE IF EXISTS judge_room_ratings;
DROP TABLE IF EXISTS judge_room_results;
DROP TABLE IF EXISTS judge_shadow_preferences;
COMMIT;
