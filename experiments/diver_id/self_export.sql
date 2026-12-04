-- psql -qX --csv -v ON_ERROR_STOP=1 -v first_day=2026-11-10 -v end_day=2026-12-03
-- Redirect to a private file. The CSV includes private storage paths.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';

SELECT
    c.id, v.id AS video, coalesce(v.session_id, 0) AS session, v.recorded_at,
    c.start_s AS t, c.trimmed_start_s AS cut_start, c.trimmed_end_s AS cut_end, c.end_s,
    coalesce(c.detector_meta->>'t_s', c.detector_meta->>'t')::double precision AS hit,
    d.is_primary_user AS is_self, c.diver_id AS diver, c.triage_status,
    c.assignment_parent_id, c.sync_partner_id, m.storage_path, m.size_bytes
FROM session_clip_candidates AS c
JOIN session_videos AS v ON v.id = c.session_video_id
JOIN divers AS d ON d.id = c.diver_id
JOIN LATERAL (
    SELECT storage_path, size_bytes FROM media_cache_entries AS cache
    WHERE cache.photos_asset_id = c.photos_asset_id AND cache.status = 'ready'
      AND cache.rendition = 'original' AND cache.storage_backend = 'local_fs'
    ORDER BY cache.id DESC LIMIT 1
) AS m ON true
WHERE c.triage_status = 'kept' AND c.assignment_parent_id IS NULL AND c.sync_partner_id IS NULL
  AND NOT v.hidden AND v.deleted_at IS NULL
  AND v.recorded_at >= :'first_day'::date AND v.recorded_at < :'end_day'::date
ORDER BY v.id, c.start_s, c.id;

ROLLBACK;
