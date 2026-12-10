-- Apply before deploying the backend. Safe to re-run.
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS last_connected_at TIMESTAMP;

-- Preserve the latest known connection from sessions still retained at rollout.
UPDATE app_users AS users
SET last_connected_at = sessions.last_connected_at
FROM (
    SELECT user_id, MAX(COALESCE(last_used_at, created_at)) AS last_connected_at
    FROM user_sessions
    GROUP BY user_id
) AS sessions
WHERE users.id = sessions.user_id
  AND (users.last_connected_at IS NULL OR users.last_connected_at < sessions.last_connected_at);
