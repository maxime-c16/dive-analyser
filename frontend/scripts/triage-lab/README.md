# Triage lab

Replays a real triage sitting on a bad phone link and measures what the
reviewer lives through. Use it to compare two builds of the triage page on
the same clips and the same network.

- `traces.mjs`: seeded network traces. `metro` alternates stations
  (3–6 Mbit/s), tunnels (250–900 kbit/s) and dead zones (15–60 s, sockets
  reset after 20 s); about 1.6 Mbit/s on average. `weak` is a steady
  1 Mbit/s at 300 ms, `good` 20 Mbit/s, `wifi` 60 Mbit/s.
- `server.mjs`: serves a built frontend and mocks the triage API from
  fixtures. Every `/api` byte goes through one shaped link. Server handling
  times are the prod medians. Previews support Range and ETag, and a published
  clip's preview disappears 20 s later as in prod. The session original is
  modelled as unbufferable: it uses the link but never delivers playable bytes.
- `reviewer.mjs`: a scripted reviewer in WebKit (Safari engine) on an iPhone 13
  viewport, on the Details tab. For each clip it watches until 2 s of the dive
  have actually played, fills code, apparatus and rating, and publishes. When
  the clip does not move for 5 s it taps retry or play, like a person. After
  60 s it decides blind.
- `capture.mjs`: read-only capture of fixtures from a live server.

Fixtures contain real clips and names. They live in `frontend/.triage-lab/`,
which is gitignored. Never commit them or paste them in issues.

## Run

```sh
npx vite build --outDir /tmp/triage-new
node scripts/triage-lab/server.mjs --dist /tmp/triage-new --fixtures .triage-lab/fixtures --port 4801 &
node scripts/triage-lab/reviewer.mjs --base http://127.0.0.1:4801 --profile metro --seed 7 --minutes 10 --out new-metro.json
```

Run the build you compare against on another port with the same profile and
seed. Runs are timed in the page, so two can run side by side.

## Metrics

Per clip, from the moment it appears:

- **Perceived wait**: time to the first moving frame, plus time the previous
  publish kept this clip from appearing, plus time the publish button stayed
  disabled after the form was filled. This is what "slow" feels like.
- **Inconsistencies**: everything that breaks trust:
  - taps on play or retry that the reviewer had to make;
  - publishes that had to be repeated;
  - freezes (more than 1 s without progress after the first frame);
  - error banners;
  - dives decided without 2 s of them seen (blind);
  - and clips the reviewer could not get past.

  Reported per 100 decided clips.
- **Clips per minute**, and **MB per clip** downloaded (lookahead included).

## Checking prod after a deploy

Triage telemetry lands in `clip_triage_events` (`occurred_at` is UTC). The new
page logs `clip_ready` (`ms` from shown to first frame, `local`, `ready_ahead`),
`media_fetch` (bytes, ms, attempts, resumed) and `sync` / `sync_failed` for
decisions that needed retries.

```sql
-- Time to first frame on phone, per day.
select date_trunc('day', occurred_at) as day,
       percentile_cont(0.5) within group (order by (data->>'ms')::float) as p50_ms,
       percentile_cont(0.95) within group (order by (data->>'ms')::float) as p95_ms,
       avg(((data->>'local')::boolean)::int) as local_share
from clip_triage_events
where event = 'clip_ready' and (data->>'mobile')::boolean
group by 1 order by 1 desc limit 14;

-- Playback failures and failed saves per 100 decisions, per day.
select date_trunc('day', occurred_at) as day,
       100.0 * count(*) filter (where event = 'playback_failure')
         / nullif(count(*) filter (where event = 'decision'), 0) as failures_per_100,
       100.0 * count(*) filter (where event = 'sync_failed')
         / nullif(count(*) filter (where event = 'decision'), 0) as refused_saves_per_100
from clip_triage_events
group by 1 order by 1 desc limit 14;
```

## Cold start without private fixtures

Build the frontend, then run the following from `frontend/` with FFmpeg and
Playwright WebKit installed. Each argument is a built frontend directory.

```sh
node scripts/triage-lab/cold-start.mjs dist
PUBLISH_MS=3500 node scripts/triage-lab/cold-start.mjs /tmp/old-build dist
```

The Assign queue returns three candidates with no preview. The original
never answers. After `PUBLISH_MS` (default 500 ms) all three preview links
become available through both the individual and batch API mocks. WebKit
uses an iPhone 13 viewport and a fresh context per build. The reviewer
waits one second after playback starts before tapping Ignore. The script
reports each elapsed time from the clip appearing to the first small
forward step of a playing video, excluding the initial seek. These timings
include polling, loading and decoding. They exclude authentication, the
initial list request, mobile network shaping and real server rendering.
Use the shaped lab above to study bandwidth or real review throughput.

To measure the worker separately, run this from `mac-agent/` with its Python
dependencies installed. The benchmark uses a local synthetic 1080p60 video,
twelve five-second windows and real FFmpeg. The delay models a fixed 150 ms
per lease request and upload. It excludes detection, other queues, personal
inference and remote storage. Use the same script against both revisions.

```sh
PYTHONPATH=. python3 scripts/bench_triage_previews.py --delay-ms 150
```
