-- add_reels_listing_indexes.sql — For You recent, new-arrival and social affinity reads.
--
-- Additive only. Each For You page reads listed dives in index order and
-- checks eligibility on those IDs only (reels_ranking._walk_recent and the
-- arrivals window), so a page's work stays bounded as the catalogue grows.
-- The predicate must stay identical to reels.listed(). The two
-- dive_sync_pairs indexes serve reels_context._synchro_partners, which reads
-- reviewed pairs from each side of the viewer's own profiles; their predicate
-- must stay identical to its filter. The remaining indexes support recent
-- viewer activity lookups in reels_context._social.
--
-- Apply AFTER add_reels.sql and BEFORE deploying the backend that reads
-- reel_visits.walk_at. CREATE INDEX CONCURRENTLY cannot run inside a
-- transaction block: run `psql -v ON_ERROR_STOP=1 -f` on this file (psql sends
-- each statement on its own; no BEGIN/COMMIT, no `psql -c` with both).
-- Idempotent. If a build was interrupted, the index exists but is INVALID and
-- IF NOT EXISTS skips it: check pg_index.indisvalid, DROP INDEX CONCURRENTLY
-- the invalid one and apply again. Requires add_dive_sync_pairs.sql.
-- Rollback (safe: queries stay correct, slower): DROP INDEX CONCURRENTLY IF
-- EXISTS each of ix_dives_reels_recent, ix_dives_reels_arrivals,
-- ix_dive_sync_pairs_reviewed_first, ix_dive_sync_pairs_reviewed_second,
-- ix_dive_likes_reels_viewer, ix_dive_comments_reels_viewer and
-- ix_session_votes_reels_viewer.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dives_reels_recent
    ON dives (dive_datetime DESC, id DESC)
    WHERE visibility = 'public' AND diver_id IS NOT NULL AND is_lineup IS FALSE
      AND video_uuid IS NOT NULL AND video_uuid <> '';
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dives_reels_arrivals
    ON dives ((COALESCE(synced_at, created_at)) DESC, id DESC)
    WHERE visibility = 'public' AND diver_id IS NOT NULL AND is_lineup IS FALSE
      AND video_uuid IS NOT NULL AND video_uuid <> '';
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dive_sync_pairs_reviewed_first
    ON dive_sync_pairs (first_diver_id)
    WHERE source = 'reviewed' AND conflict IS FALSE;
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dive_sync_pairs_reviewed_second
    ON dive_sync_pairs (second_diver_id)
    WHERE source = 'reviewed' AND conflict IS FALSE;

CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dive_likes_reels_viewer
    ON dive_likes (user_id, created_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_dive_comments_reels_viewer
    ON dive_comments (user_id, created_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_session_votes_reels_viewer
    ON session_votes (user_id, created_at);
