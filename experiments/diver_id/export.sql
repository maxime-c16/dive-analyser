-- Run with psql -qX --csv -v ON_ERROR_STOP=1 and redirect to a private clips.csv.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';

SELECT
    c.id, v.id AS video, coalesce(v.session_id, 0) AS session, v.recorded_at,
    c.start_s AS t, c.trimmed_start_s AS cut_start,
    nullif(c.detector_meta->>'t_s', '')::double precision AS hit,
    c.diver_id AS diver, c.triage_status, c.assignment_parent_id, c.sync_partner_id,
    EXISTS (
        SELECT 1
        FROM user_diver_access AS access
        JOIN app_users AS account ON account.id = access.user_id
        WHERE access.diver_id = c.diver_id
          AND access.access_kind = 'OWNER'
          AND account.is_active
    ) AS linked
FROM session_clip_candidates AS c
JOIN session_videos AS v ON v.id = c.session_video_id
WHERE c.triage_status = 'kept' AND v.deleted_at IS NULL AND NOT v.hidden
ORDER BY v.id, c.start_s, c.id;

ROLLBACK;
