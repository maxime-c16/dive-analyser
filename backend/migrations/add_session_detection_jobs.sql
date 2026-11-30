BEGIN;

CREATE TABLE IF NOT EXISTS session_detection_jobs (
    session_video_id INTEGER PRIMARY KEY REFERENCES session_videos(id) ON DELETE CASCADE,
    requested_by INTEGER REFERENCES app_users(id) ON DELETE SET NULL,
    source_etag VARCHAR(80) NOT NULL,
    status VARCHAR(16) NOT NULL CONSTRAINT ck_session_detection_status
        CHECK (status IN ('queued', 'running', 'complete', 'unsupported', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    queued_at TIMESTAMP NOT NULL,
    claim_until TIMESTAMP,
    agent_id VARCHAR(100),
    claim_token VARCHAR(36),
    run_id INTEGER REFERENCES session_clip_runs(id) ON DELETE SET NULL,
    proposal_count INTEGER
);

CREATE INDEX IF NOT EXISTS ix_session_detection_queue
    ON session_detection_jobs (status, claim_until, queued_at);

COMMIT;
