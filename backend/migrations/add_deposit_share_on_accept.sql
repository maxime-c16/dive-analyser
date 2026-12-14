-- Apply before deploying the backend. Existing deposits keep their original visibility.
ALTER TABLE dives ADD COLUMN IF NOT EXISTS share_on_accept BOOLEAN NOT NULL DEFAULT false;
