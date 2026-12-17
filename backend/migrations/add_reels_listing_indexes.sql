-- add_reels_listing_indexes.sql — For You recent and new-arrival reads.
--
-- Additive only. Each For You page reads listed dives in index order and
-- checks eligibility on those IDs only (reels_ranking._walk_recent and the
-- arrivals window), so a page's work stays bounded as the catalogue grows.
-- The predicate must stay identical to reels.listed().
--
-- Apply AFTER add_reels.sql and BEFORE deploying the backend that reads
-- reel_visits.walk_at. CREATE INDEX CONCURRENTLY cannot run inside a
-- transaction block: run `psql -v ON_ERROR_STOP=1 -f` on this file (psql sends
-- each statement on its own; no BEGIN/COMMIT, no `psql -c` with both).
-- Idempotent. If a build was interrupted, the index exists but is INVALID and
-- IF NOT EXISTS skips it: check pg_index.indisvalid, DROP INDEX CONCURRENTLY
-- the invalid one and apply again.
-- Rollback (safe: queries stay correct, slower): DROP INDEX CONCURRENTLY IF
-- EXISTS ix_dives_reels_recent; DROP INDEX CONCURRENTLY IF EXISTS
-- ix_dives_reels_arrivals;
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dives_reels_recent
    ON dives (dive_datetime DESC, id DESC)
    WHERE visibility = 'public' AND diver_id IS NOT NULL AND is_lineup IS FALSE
      AND video_uuid IS NOT NULL AND video_uuid <> '';
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dives_reels_arrivals
    ON dives ((COALESCE(synced_at, created_at)) DESC, id DESC)
    WHERE visibility = 'public' AND diver_id IS NOT NULL AND is_lineup IS FALSE
      AND video_uuid IS NOT NULL AND video_uuid <> '';
