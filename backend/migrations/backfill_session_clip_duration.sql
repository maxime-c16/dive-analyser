-- Session clip cuts were ingested without their probed duration, so the
-- media migration could not size their Light/HQ work and blocked them
-- ("source_size_or_duration_unknown"). Fill the duration, never overwrite:
--   1. the probed value kept on the clip's original cache entry (same bytes);
--   2. else the cut window of the clip that produced these bytes (the upload
--      was checked against it within 15 %, at the same cut revision).
-- Idempotent. Then return the blocked migration items to pending.
BEGIN;

UPDATE media_blobs b
SET duration_seconds = c.duration_seconds
FROM (
    SELECT checksum_sha256, max(duration_seconds) AS duration_seconds
    FROM media_cache_entries
    WHERE rendition = 'original' AND duration_seconds > 0
    GROUP BY checksum_sha256
) c
WHERE b.rendition_semantics = 'session_clip_cut'
  AND b.duration_seconds IS NULL
  AND c.checksum_sha256 = b.sha256;

UPDATE media_blobs b
SET duration_seconds = w.duration_seconds
FROM (
    SELECT r.blob_sha256,
           max(GREATEST(0.5,
               coalesce(s.trimmed_end_s, s.end_s) - coalesce(s.trimmed_start_s, s.start_s)
           )) AS duration_seconds
    FROM media_revisions r
    JOIN session_clip_candidates s
      ON s.id = (r.source_provenance ->> 'candidate_id')::int
     AND s.cut_revision = (r.source_provenance ->> 'cut_revision')::int
    WHERE r.rendition_semantics = 'session_clip_cut'
      AND r.source_provenance ? 'candidate_id'
      AND r.source_provenance ? 'cut_revision'
    GROUP BY r.blob_sha256
) w
WHERE b.rendition_semantics = 'session_clip_cut'
  AND b.duration_seconds IS NULL
  AND w.blob_sha256 = b.sha256;

UPDATE media_migration_items
SET status = 'pending', reason = NULL
WHERE status = 'blocked' AND reason = 'source_size_or_duration_unknown';

COMMIT;
