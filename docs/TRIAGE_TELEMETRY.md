# Clip triage telemetry

The triage screen records each reviewer action in `clip_triage_events` so we can
see how clips really get triaged: which keys or taps are used, how often the
suggested diver is right, and where time goes. Events are buffered in the
browser, sent in batches of 20 (every 5 s and when the page is hidden) to
`POST /api/v1/clip-triage/events`, and deduplicated on `(client_session, seq)`.
Only clip managers can record events. Telemetry never blocks triage: failures
are retried later and dropped after 200 queued events.

## Table

| Column | Meaning |
|---|---|
| `user_id` | reviewer |
| `client_session` | one page load; groups a sitting |
| `seq` | order within the page load |
| `event` | `clip_shown`, `decision`, `undo`, `detail_field`, `playback_play`, `playback_retry`, `playback_failure` |
| `candidate_id`, `session_id` | the clip and its training session |
| `data` | event fields (JSON, at most 2 KB) |
| `occurred_at` | client time (UTC), clamped to server time when off by more than 2 days |

## Event fields (`data`)

Every event: `tab` (`pending` = assign, `incomplete` = details, `recent`),
`mobile`, `input` (last input: `key:Enter`, `key:letter`, `key:digit`,
`key:ArrowRight`, `key:cmd+Backspace`, `pointer`, `touch`…), `ms` (time since
the clip appeared).

- `clip_shown`: `suggested` (top 3 diver ids from the rotation), `queue`
  (clips loaded), `preview`, `detection`.
- `decision`: `action` (`assign`, `skip`, `reject`, `publish`, `save_draft`,
  `save_recent`), `express` (1-tap), `plays`, `peeks` (Shift whole clip),
  `letters` (name letters typed). Assignments add `diver_id`, `mode`,
  `extra_divers`, `suggested_rank` (position of the chosen diver in the
  rotation ranking, -1 if absent) and `chip_rank`. Details add `code`,
  `apparatus`, `phased`. Skips add `likely` (the suggested diver).
- `undo`: `tab` of the undone action.
- `detail_field`: `field` (`code`, `apparatus`, `rating`, `phase1`, `phase2`)
  and `value`; for codes, `suggested` tells whether the diver's last code was
  accepted.

- `playback_play` and `playback_retry` record manual resume and restart requests
  with the current attempt number.
- `playback_failure` records a media error, stalled playback, rejected play
  request, or blocked autoplay. Recovery events include the source kind
  (preview/original), attempt, media error code, readiness and seek state.
  No media URL or error message is stored.

## Health check

`backend/scripts/triage_health.py` says whether triage is broken right now
(`backend/app/services/triage_health.py`). It prints nothing when healthy, and
one line per problem otherwise:

- at least 3 clips to review have waited over 90 minutes for their preview;
- at least 4 clips, and 3 % of those reviewed, stalled in the last hour.

It is read-only. Run it after a deploy that touches triage, or when a reviewer
reports a problem:

```bash
ssh diveanalyzer-server docker exec dive-analyser-backend-1 python scripts/triage_health.py
```

## Queries

```sql
-- How often the suggested diver is right, by device.
SELECT data->>'mobile' AS mobile,
       count(*) AS assigned,
       avg(((data->>'suggested_rank')::int = 0)::int) AS top1,
       avg(((data->>'suggested_rank')::int BETWEEN 0 AND 2)::int) AS top3
FROM clip_triage_events
WHERE event = 'decision' AND data->>'action' = 'assign'
GROUP BY 1;

-- Time per decision and input mix, per sitting.
SELECT client_session, data->>'action' AS action, data->>'input' AS input,
       count(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY (data->>'ms')::int) AS median_ms
FROM clip_triage_events
WHERE event = 'decision'
GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC;

-- Skip/assign rhythm in one session, in review order.
SELECT occurred_at, candidate_id, data->>'action' AS action, data->>'diver_id' AS diver,
       data->>'suggested_rank' AS rank, data->>'ms' AS ms
FROM clip_triage_events
WHERE event = 'decision' AND session_id = :session_id
ORDER BY client_session, seq;
```
