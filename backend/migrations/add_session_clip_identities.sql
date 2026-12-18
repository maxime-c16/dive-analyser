-- Additive store for the diver appearance vector of each triage candidate.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS session_clip_identities (
    candidate_id integer PRIMARY KEY REFERENCES session_clip_candidates(id) ON DELETE CASCADE,
    model varchar(40) NOT NULL,
    source_etag varchar(80) NOT NULL,
    detection_s double precision NOT NULL,
    done boolean NOT NULL DEFAULT false,
    lease varchar(32),
    claimed_until timestamp without time zone,
    attempts integer NOT NULL DEFAULT 0,
    crops integer NOT NULL DEFAULT 0,
    doubt boolean NOT NULL DEFAULT false,
    ambiguous boolean NOT NULL DEFAULT false,
    subject_conf double precision,
    vector bytea,
    auto_diver_id integer,
    auto_at timestamp without time zone,
    auto_outcome varchar(12),
    auto_resolved_at timestamp without time zone,
    updated_at timestamp without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

COMMIT;
