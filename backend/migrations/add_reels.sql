-- Apply before deploying the For You API. Roll back code first and keep these tables.
BEGIN;
CREATE TABLE IF NOT EXISTS reel_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    recommend_my_dives BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE TABLE IF NOT EXISTS reel_visits (
    id VARCHAR(32) PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    created_at TIMESTAMP NOT NULL,
    pages INTEGER NOT NULL DEFAULT 0,
    exhausted BOOLEAN NOT NULL DEFAULT FALSE
);
ALTER TABLE reel_visits ADD COLUMN IF NOT EXISTS walk_at TIMESTAMP;
ALTER TABLE reel_visits ADD COLUMN IF NOT EXISTS walk_id INTEGER;
CREATE INDEX IF NOT EXISTS ix_reel_visits_viewer ON reel_visits(user_id, created_at);
CREATE INDEX IF NOT EXISTS ix_reel_visits_expiry ON reel_visits(created_at);
CREATE TABLE IF NOT EXISTS reel_impressions (
    id VARCHAR(32) PRIMARY KEY,
    visit_id VARCHAR(32) NOT NULL REFERENCES reel_visits(id) ON DELETE CASCADE,
    dive_id INTEGER NOT NULL REFERENCES dives(id) ON DELETE CASCADE,
    page INTEGER NOT NULL,
    position INTEGER NOT NULL,
    features JSON NOT NULL,
    first_view TIMESTAMP,
    signals INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT uq_reel_visit_dive UNIQUE (visit_id, dive_id),
    CONSTRAINT uq_reel_visit_slot UNIQUE (visit_id, page, position)
);
ALTER TABLE reel_impressions ADD COLUMN IF NOT EXISTS reward_at TIMESTAMP;
ALTER TABLE reel_impressions ADD COLUMN IF NOT EXISTS hide_version INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS ix_reel_impressions_dive_id ON reel_impressions(dive_id);
CREATE TABLE IF NOT EXISTS reel_hides (
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    dive_id INTEGER NOT NULL REFERENCES dives(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, dive_id)
);
ALTER TABLE reel_hides ADD COLUMN IF NOT EXISTS impression_id VARCHAR(32)
    REFERENCES reel_impressions(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_reel_hides_impression_id ON reel_hides(impression_id);
CREATE INDEX IF NOT EXISTS ix_reel_hides_dive_id ON reel_hides(dive_id);
COMMIT;
