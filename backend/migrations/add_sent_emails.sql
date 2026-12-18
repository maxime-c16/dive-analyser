-- Member emails as sent, for the administrators' digest (services/email_mirror.py).
-- A row keeps the raw message until the digest carries it, then only the
-- summary (kind, recipient, subject, status) remains.
-- Apply BEFORE deploying the code (the code skips recording without it). Idempotent.
BEGIN;
CREATE TABLE IF NOT EXISTS sent_emails (
    id SERIAL PRIMARY KEY,
    sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    kind VARCHAR(32) NOT NULL,
    user_id INTEGER REFERENCES app_users(id) ON DELETE SET NULL,
    to_name VARCHAR(120) NOT NULL DEFAULT '',
    subject VARCHAR(300) NOT NULL DEFAULT '',
    ok BOOLEAN NOT NULL,
    error VARCHAR(120),
    raw BYTEA,
    mirrored_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_sent_emails_pending ON sent_emails(mirrored_at, sent_at);
COMMIT;
