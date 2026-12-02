-- Apply before deploying the backend. Idempotent.
-- New triage clips default to club sharing, like browser uploads.
-- Existing rows keep their stored visibility: a pending candidate can hold an
-- explicit private choice that no column distinguishes from the old default.
ALTER TABLE session_clip_candidates ALTER COLUMN visibility SET DEFAULT 'public';
