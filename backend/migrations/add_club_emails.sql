-- The club emails: one-tap reactions in the club's words ("✨ Propre", ...),
-- the link tokens that let a recipient answer from an email, the vote for the
-- plongeon du jour, and the log that keeps every email to one send.
-- Apply BEFORE deploying the code. Idempotent.
--
-- dive_reactions: one row per (dive, member, kind). The heart stays in
-- dive_likes. kind is a key of the app's reaction catalog
-- (backend/app/assets/reactions.json); the catalog grows without a migration,
-- so the database does not constrain it.
-- email_action_tokens: one token per email, scoped to its recipient. It can
-- only record that recipient's reactions on dives they may already see; it
-- never signs anyone in (emails get forwarded). Only the SHA-256 is stored.
BEGIN;
CREATE TABLE IF NOT EXISTS dive_reactions (
    dive_id INTEGER NOT NULL REFERENCES dives(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    kind VARCHAR(16) NOT NULL,
    source VARCHAR(8) NOT NULL DEFAULT 'app',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (dive_id, user_id, kind),
    CONSTRAINT ck_dive_reaction_source CHECK (source IN ('app', 'email'))
);
ALTER TABLE dive_reactions DROP CONSTRAINT IF EXISTS ck_dive_reaction_kind;
CREATE INDEX IF NOT EXISTS ix_dive_reactions_user_created ON dive_reactions(user_id, created_at);

CREATE TABLE IF NOT EXISTS email_action_tokens (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMP NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_email_action_tokens_user ON email_action_tokens(user_id);

-- session_votes: one vote per member and session, on someone else's plongeon.
CREATE TABLE IF NOT EXISTS session_votes (
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    dive_id INTEGER NOT NULL REFERENCES dives(id) ON DELETE CASCADE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (session_id, user_id)
);
CREATE INDEX IF NOT EXISTS ix_session_votes_dive ON session_votes(dive_id);

-- club_email_log: what was sent to whom. kind: session, reactions, vote,
-- result, then_now, next_session. ref names the subject (a session id, an
-- occurrence id, a send time); (user, kind, ref) is sent once.
CREATE TABLE IF NOT EXISTS club_email_log (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    kind VARCHAR(16) NOT NULL,
    ref VARCHAR(40) NOT NULL,
    sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_club_email_log UNIQUE (user_id, kind, ref)
);
CREATE INDEX IF NOT EXISTS ix_club_email_log_kind_sent ON club_email_log(kind, sent_at);
COMMIT;
