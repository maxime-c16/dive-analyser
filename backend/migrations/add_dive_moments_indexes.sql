-- add_dive_moments_indexes.sql — "was there an earlier one?" per clip.
--
-- Additive only. services/dive_moments asks, for each clip on a page, whether
-- the diver has an earlier individual dive at that height, of that code, a
-- success or a perfect on it, and when the diver's history starts. These
-- indexes answer each question with a short index read instead of the
-- divers' whole history. Their predicate must stay identical to
-- dive_moments._history().
--
-- Apply before or after deploying the backend that reads them (the queries
-- are correct without them, only slower). CREATE INDEX CONCURRENTLY cannot run
-- inside a transaction block: run `psql -v ON_ERROR_STOP=1 -f` on this file.
-- Idempotent. If a build was interrupted, DROP INDEX CONCURRENTLY the INVALID
-- index and apply again.
-- Rollback (safe): DROP INDEX CONCURRENTLY IF EXISTS ix_dives_moments_code,
-- ix_dives_moments_start.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dives_moments_code
    ON dives (diver_id, height, dive_code, dive_datetime)
    WHERE is_lineup IS FALSE AND is_sync IS NOT TRUE;
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dives_moments_start
    ON dives (diver_id, dive_datetime)
    WHERE is_lineup IS FALSE AND is_sync IS NOT TRUE;
