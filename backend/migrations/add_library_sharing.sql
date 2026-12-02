-- Apply before deploying the backend. Apply add_automatic_reviews.sql first
-- if it has not already been applied.
BEGIN;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS library_sharing_enabled BOOLEAN NOT NULL DEFAULT true;

ALTER TABLE dives ADD COLUMN IF NOT EXISTS club_members_only BOOLEAN NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS dive_library_backfill (
    dive_id INTEGER PRIMARY KEY REFERENCES dives(id) ON DELETE CASCADE,
    applied_at TIMESTAMP NOT NULL,
    rolled_back_at TIMESTAMP
);
COMMIT;
