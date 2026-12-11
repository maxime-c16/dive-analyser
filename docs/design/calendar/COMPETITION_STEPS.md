# Competition checklist
A competition resource with a `deadline_kind` is a checklist item. A regular
registration link without that field remains informational. Existing event
editing authorization and calendar visibility apply.

- Add or remove checklist resources with `PATCH /api/v1/calendar/events/{id}`
  and `expected_version`. `resources` is a full replacement: retain other
  resources, pass their IDs when editing them, and omit IDs for new entries.
- Change one existing resource with
  `PATCH /api/v1/calendar/events/{id}/resources/{resource_id}`. Send
  `expected_version` and only the fields to change: `label`, `url`,
  `opens_at`, `due_at`. An explicit null clears the corresponding date/link.
  Unset fields, the resource ID and existing checkmarks are preserved.
- A member marks their own step done using
  `PUT /api/v1/calendar/events/{id}/resources/{resource_id}/completion`
  with `{"completed": true}` (or false to undo). This is not a confirmation
  from an external service. No registration is submitted by the app.
- A published competition reminds interested members once at a known opening,
  and at J-7 and J-1 before a known deadline. A completed step, lost access,
  withdrawal or the existing calendar reminder preference suppresses sending.
  Daily reminders are local to the event's time zone; API writers should use
  ISO timestamps with an offset.

Example: for Eindhoven, add a registration resource with `official_entry`
and a dive-sheet resource with `dive_sheet`. Record the January 15 cutoff
once its time convention is confirmed; for the sheets, leave timestamps null
until the organizer gives a date rather than interpreting “February” as
February 1. Do not store participant or organizer records in git.

This version tracks completion per member only; marking a single club entry
on behalf of the whole roster is not supported. It is not a prerequisite for
viewing a checklist or marking one's own steps done.

Apply `backend/migrations/add_calendar_steps.sql` after the existing calendar
migrations and before running the new backend or worker. Keep the additive
schema in place if rolling back the app.
