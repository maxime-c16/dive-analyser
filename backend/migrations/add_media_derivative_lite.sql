-- Lite rendition (transform ffmpeg-h264-web-v5): allow role 'lite' in the
-- durable-derivative ledger. Apply BEFORE deploying the backend that ships
-- v5. Additive: old code never writes 'lite'. Idempotent (drop + re-add).
BEGIN;
ALTER TABLE media_derivatives DROP CONSTRAINT IF EXISTS ck_media_derivative_role;
ALTER TABLE media_derivatives ADD CONSTRAINT ck_media_derivative_role
    CHECK (role IN ('hq', 'light', 'lite', 'poster'));
COMMIT;
