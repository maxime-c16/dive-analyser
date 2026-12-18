-- add_reels_smack_index.sql — For You reads the newest listed smacks.
--
-- Additive only. reels_ranking reads smacks as their own source, newest first.
-- Without this index that read scans every dive. The predicate must stay
-- identical to reels.listed() plus is_smack IS TRUE.
--
-- Apply AFTER add_reels_listing_indexes.sql, before or after deploying the
-- backend that reads it (the query is correct without it, only slower).
-- CREATE INDEX CONCURRENTLY cannot run inside a transaction block: run
-- `psql -v ON_ERROR_STOP=1 -f` on this file. Idempotent. If a build was
-- interrupted, DROP INDEX CONCURRENTLY the INVALID index and apply again.
-- Rollback (safe): DROP INDEX CONCURRENTLY IF EXISTS ix_dives_reels_smacks.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dives_reels_smacks
    ON dives (dive_datetime DESC, id DESC)
    WHERE visibility = 'public' AND diver_id IS NOT NULL AND is_lineup IS FALSE
      AND video_uuid IS NOT NULL AND video_uuid <> '' AND is_smack IS TRUE;
