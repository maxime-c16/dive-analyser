-- Additive. Apply before the server rollout that posts a diver's clips to an
-- iCloud shared album. Existing rows are the primary diver's library copies.
ALTER TABLE photos_mirror_imports ADD COLUMN IF NOT EXISTS target VARCHAR(40) NOT NULL DEFAULT 'library';
ALTER TABLE photos_mirror_imports DROP CONSTRAINT IF EXISTS photos_mirror_imports_dive_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS uq_photos_mirror_imports_dive_target ON photos_mirror_imports(dive_id, target);
