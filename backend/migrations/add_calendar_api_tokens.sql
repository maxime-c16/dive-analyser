-- Scoped personal API tokens for calendar automation (MCP / CLI / bots).
-- Additive and idempotent: safe to re-run.
-- Apply MANUALLY after the calendar migrations and before minting tokens.
-- Without this table, bearer tokens fail closed (401) while browser calendar
-- sessions continue working unchanged.
-- Rollback: keep the table (no reader once the backend is rolled back).
-- No down migration.
BEGIN;

CREATE TABLE IF NOT EXISTS calendar_api_tokens (
 id SERIAL PRIMARY KEY,
 user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
 name VARCHAR(120) NOT NULL,
 token_prefix VARCHAR(16) NOT NULL,
 token_hash VARCHAR(64) NOT NULL,
 scope VARCHAR(24) NOT NULL,
 created_at TIMESTAMP NOT NULL DEFAULT now(),
 expires_at TIMESTAMP,
 revoked_at TIMESTAMP,
 last_used_at TIMESTAMP,
 CONSTRAINT ck_calendar_api_token_scope CHECK (scope IN ('calendar:read', 'calendar:write'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_calendar_api_tokens_hash
 ON calendar_api_tokens (token_hash);

CREATE INDEX IF NOT EXISTS ix_calendar_api_tokens_user
 ON calendar_api_tokens (user_id, revoked_at);

COMMIT;
