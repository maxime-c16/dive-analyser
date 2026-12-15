-- Apply once, after deploying the backend that ships it.
-- Every dive is visible to signed-in users unless its diver made it private.
-- Until now 'private' was also a default (third-party deposits, dives of
-- divers without an account, deposits accepted without sharing), and no
-- column tells those apart from a diver's own choice: all of them go public.
-- One-time: the backup table doubles as the completion marker, so running
-- the file again changes nothing and never overrides a later private choice.
-- Backout: restores the dives this run flipped that nobody has edited since
-- (the flip stamps updated_at = flipped_at, both now() in one transaction),
-- so a later choice by the diver is never overwritten:
--   UPDATE dives d SET visibility = 'private', updated_at = now()
--   FROM dives_visibility_backfill_2026_12 b
--   WHERE d.id = b.dive_id AND d.visibility = 'public' AND d.updated_at <= b.flipped_at;
DO $$
BEGIN
    IF to_regclass('public.dives_visibility_backfill_2026_12') IS NOT NULL THEN
        RAISE NOTICE 'dives_public_by_default already applied; nothing to do';
        RETURN;
    END IF;
    CREATE TABLE dives_visibility_backfill_2026_12 (
        dive_id integer PRIMARY KEY,
        flipped_at timestamp NOT NULL DEFAULT now()
    );
    INSERT INTO dives_visibility_backfill_2026_12 (dive_id)
    SELECT id FROM dives WHERE visibility = 'private';
    -- updated_at moves the dataset revision, so cached aggregates refresh.
    UPDATE dives SET visibility = 'public', share_on_accept = false, updated_at = now()
    WHERE id IN (SELECT dive_id FROM dives_visibility_backfill_2026_12);
    -- The account-level opt-out is gone; keep the unused column true.
    UPDATE app_users SET library_sharing_enabled = true WHERE library_sharing_enabled IS FALSE;
END
$$;
