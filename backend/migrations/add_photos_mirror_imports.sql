-- Additive. Apply before the server rollout; retain this table on rollback
-- (it maps imported Photos UUIDs to dives, which keeps sync from duplicating them).
CREATE TABLE IF NOT EXISTS photos_mirror_imports (
    id SERIAL PRIMARY KEY,
    dive_id INTEGER NOT NULL UNIQUE REFERENCES dives(id) ON DELETE CASCADE,
    candidate_id INTEGER REFERENCES session_clip_candidates(id) ON DELETE SET NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    agent_id VARCHAR(100),
    lease_token VARCHAR(36),
    claimed_until TIMESTAMP,
    last_error VARCHAR(240),
    local_uuid VARCHAR(100) UNIQUE,
    source_etag VARCHAR(80),
    sha256 VARCHAR(64),
    size_bytes BIGINT,
    metadata_sha256 VARCHAR(64),
    metadata_checked_at TIMESTAMP,
    metadata_retry_at TIMESTAMP,
    imported_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_photos_mirror_imports_status ON photos_mirror_imports(status);
