-- psql -qX --csv -v ON_ERROR_STOP=1 -v after_id=0
-- Run read-only and redirect to queue.csv outside the repository.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';

SELECT
    c.id, v.id AS video, coalesce(v.session_id, 0) AS session, v.recorded_at,
    c.start_s AS t, c.end_s, c.cut_revision, coalesce(v.etag, '') AS etag,
    (c.detector_meta->>'t_s')::double precision AS hit
FROM session_clip_candidates AS c
JOIN session_videos AS v ON v.id = c.session_video_id
WHERE c.id > :'after_id'::int
  AND c.triage_status = 'pending' AND c.assignment_parent_id IS NULL AND c.diver_id IS NULL
  AND c.trimmed_start_s IS NULL AND c.trimmed_end_s IS NULL
  AND v.status = 'ready' AND NOT v.hidden AND v.deleted_at IS NULL
  AND c.detector_meta->>'t_s' IS NOT NULL
ORDER BY c.id
LIMIT 400;

ROLLBACK;
