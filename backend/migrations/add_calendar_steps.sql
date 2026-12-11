BEGIN;
ALTER TABLE event_resources ADD COLUMN IF NOT EXISTS opens_at TIMESTAMP;
CREATE INDEX IF NOT EXISTS ix_event_resources_step_due
    ON event_resources (due_at) WHERE deadline_kind IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_event_resources_step_open
    ON event_resources (opens_at) WHERE deadline_kind IS NOT NULL;
CREATE TABLE IF NOT EXISTS event_resource_completions (
    resource_id INTEGER NOT NULL REFERENCES event_resources(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    completed_at TIMESTAMP NOT NULL DEFAULT now(),
    PRIMARY KEY (resource_id, user_id)
);
ALTER TABLE calendar_alert_deliveries DROP CONSTRAINT IF EXISTS ck_calendar_alert_delivery_kind;
ALTER TABLE calendar_alert_deliveries ADD CONSTRAINT ck_calendar_alert_delivery_kind
    CHECK (kind IN ('invitation', 'change', 'cancellation', 'reminder', 'new_event', 'step'));
COMMIT;
