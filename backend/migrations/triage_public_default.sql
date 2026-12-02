-- Apply before deploying the backend. Idempotent.
-- Triage clips now default to club sharing, like browser uploads.
-- Untriaged detections only ever held the old private default; reviewed clips
-- keep whatever the reviewer chose.
BEGIN;
ALTER TABLE session_clip_candidates ALTER COLUMN visibility SET DEFAULT 'public';
UPDATE session_clip_candidates
SET visibility = 'public'
WHERE visibility = 'private'
  AND triage_status = 'pending'
  AND triaged_at IS NULL
  AND dive_id IS NULL;
COMMIT;
