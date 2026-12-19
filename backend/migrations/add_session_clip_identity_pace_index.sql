-- add_session_clip_identity_pace_index.sql — DiverID progress reads the worker's latest results.
--
-- Additive only. The session's DiverID bar estimates the time left from the
-- newest results the worker stored. Without this index that read scans the
-- table. The predicate must stay identical to the pace read in
-- clip_identity.progress().
--
-- Apply AFTER add_session_clip_identities.sql, before or after deploying the
-- backend that reads it (the query is correct without it, only slower).
-- CREATE INDEX CONCURRENTLY cannot run inside a transaction block: run
-- `psql -v ON_ERROR_STOP=1 -f` on this file. Idempotent. If a build was
-- interrupted, DROP INDEX CONCURRENTLY the INVALID index and apply again.
-- Rollback (safe): DROP INDEX CONCURRENTLY IF EXISTS ix_session_clip_identities_pace.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_session_clip_identities_pace
    ON session_clip_identities (updated_at DESC)
    WHERE done IS TRUE AND attempts > 0;
