-- Private input. Redirect psql -qX --csv -v ON_ERROR_STOP=1 outside Git.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
SELECT c.id, v.id AS video, coalesce(v.session_id, 0) AS session, v.recorded_at,
       c.start_s AS t, c.end_s, c.cut_revision, c.trimmed_start_s AS cut_start,
       c.trimmed_end_s AS cut_end,
       coalesce(c.detector_meta->>'t_s', c.detector_meta->>'t')::double precision AS hit,
       c.diver_id AS diver, c.triage_status, c.reject_reason, c.triaged_at,
       c.skipped_at, coalesce(v.etag, '') AS etag
FROM session_clip_candidates c JOIN session_videos v ON c.session_video_id = v.id
WHERE v.deleted_at IS NULL AND NOT v.hidden AND v.status = 'ready'
  AND c.assignment_parent_id IS NULL AND c.sync_partner_id IS NULL
  AND NOT EXISTS (SELECT 1 FROM session_clip_candidates e WHERE e.assignment_parent_id = c.id)
  AND v.recorded_at IS NOT NULL
ORDER BY v.recorded_at, c.start_s, c.id;
ROLLBACK;
