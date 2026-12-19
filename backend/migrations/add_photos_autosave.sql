-- Opt-in "save my dives to Photos": one settings row per account and the
-- clips already saved (in the app or by the iPhone Shortcut). Additive.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS photos_autosave_settings (
    user_id integer PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    enabled boolean NOT NULL DEFAULT false,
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

COMMIT;
