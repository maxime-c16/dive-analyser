-- Additive: one take-off portrait (diver card) per clip candidate window.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS session_clip_diver_cards (
    candidate_id integer PRIMARY KEY REFERENCES session_clip_candidates(id) ON DELETE CASCADE,
    start_ms integer NOT NULL,
    end_ms integer NOT NULL,
    kind varchar(8) NOT NULL,
    descriptor bytea,
    created_at timestamp without time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_session_clip_diver_card_kind CHECK (kind IN ('diver', 'wide', 'none'))
);

COMMIT;
