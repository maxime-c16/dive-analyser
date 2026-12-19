-- "Save my dives to Photos" (on by default): one settings row per account and the
-- clips already saved (in the app or by the iPhone Shortcut). Additive.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS photos_autosave_settings (
    user_id integer PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    enabled boolean NOT NULL DEFAULT true,
    since timestamp without time zone NOT NULL,
    token_hash varchar(64),
    token_created_at timestamp without time zone,
    token_last_used_at timestamp without time zone,
    updated_at timestamp without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_photos_autosave_token_hash
    ON photos_autosave_settings (token_hash) WHERE token_hash IS NOT NULL;

CREATE TABLE IF NOT EXISTS photos_autosave_saved (
    user_id integer NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    dive_id integer NOT NULL REFERENCES dives(id) ON DELETE CASCADE,
    via varchar(12) NOT NULL,
    saved_at timestamp without time zone NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    PRIMARY KEY (user_id, dive_id)
);
CREATE INDEX IF NOT EXISTS ix_photos_autosave_saved_dive ON photos_autosave_saved (dive_id);

-- On by default (opt-out): existing accounts start with the clips that
-- arrive from now on, never their whole library. Newer accounts without a
-- row start from their creation (handled in the app). Only the first run
-- backfills: a re-run must not move a newer account's start to "now".
INSERT INTO photos_autosave_settings (user_id, enabled, since)
SELECT id, true, (now() AT TIME ZONE 'utc') FROM app_users
WHERE NOT EXISTS (SELECT 1 FROM photos_autosave_settings)
ON CONFLICT (user_id) DO NOTHING;

COMMIT;
