-- Reviewer actions in the clip triage screen (desktop and phone), for product analysis.
-- Additive; apply before deploying the backend that records them.
BEGIN;

CREATE TABLE IF NOT EXISTS clip_triage_events (
    id BIGSERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    client_session VARCHAR(36) NOT NULL,
    seq INTEGER NOT NULL,
    event VARCHAR(32) NOT NULL,
    candidate_id INTEGER,
    session_id INTEGER,
    data JSONB,
    occurred_at TIMESTAMP NOT NULL,
    received_at TIMESTAMP NOT NULL,
    CONSTRAINT uq_clip_triage_events_client_seq UNIQUE (client_session, seq)
);

CREATE INDEX IF NOT EXISTS ix_clip_triage_events_user_time ON clip_triage_events (user_id, occurred_at);
CREATE INDEX IF NOT EXISTS ix_clip_triage_events_session_time ON clip_triage_events (session_id, occurred_at);

COMMIT;
