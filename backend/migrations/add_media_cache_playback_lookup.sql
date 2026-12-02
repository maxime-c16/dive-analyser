-- Newest ready cache generation per (asset, rendition) for the canary and
-- default-playback legacy fallback lookup. Partial so refresh history and
-- non-playable rows stay out of the index.
BEGIN;

CREATE INDEX IF NOT EXISTS ix_media_cache_playback_lookup
    ON media_cache_entries (photos_asset_id, rendition, created_at, id)
    WHERE status = 'ready' AND storage_path <> '';

COMMIT;
