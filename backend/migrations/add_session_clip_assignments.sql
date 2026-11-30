BEGIN;

ALTER TABLE session_clip_candidates
    ADD COLUMN IF NOT EXISTS assignment_parent_id INTEGER REFERENCES session_clip_candidates(id) ON DELETE CASCADE,
    ADD COLUMN IF NOT EXISTS sync_partner_id INTEGER REFERENCES divers(id),
    ADD COLUMN IF NOT EXISTS platform_type VARCHAR(20);

CREATE INDEX IF NOT EXISTS ix_session_clip_candidates_assignment_parent
    ON session_clip_candidates (assignment_parent_id);
CREATE INDEX IF NOT EXISTS ix_session_clip_candidates_diver_queue
    ON session_clip_candidates (diver_id, triage_status, dive_id);
CREATE INDEX IF NOT EXISTS ix_session_clip_candidates_partner_queue
    ON session_clip_candidates (sync_partner_id, triage_status, dive_id);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'session_clip_candidates'::regclass AND conname = 'ck_session_clip_sync_partner') THEN
        ALTER TABLE session_clip_candidates ADD CONSTRAINT ck_session_clip_sync_partner
            CHECK (sync_partner_id IS NULL OR (diver_id IS NOT NULL AND sync_partner_id <> diver_id));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'session_clip_candidates'::regclass AND conname = 'ck_session_clip_platform_type') THEN
        ALTER TABLE session_clip_candidates ADD CONSTRAINT ck_session_clip_platform_type
            CHECK (platform_type IS NULL OR (height IS NOT NULL
                   AND (platform_type = 'platform' OR (platform_type = 'springboard' AND height IN ('1m', '3m')))));
    END IF;
END $$;

COMMIT;
