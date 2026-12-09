# Photos mirror: app-only clips back into Apple Photos

The media Mac used to work in one direction: Apple Photos → app. Session
recordings now reach the app without going through Photos (iPhone → B2 →
triage → published clip), so the primary diver's own clips can exist only in
the app. The Photos mirror copies them back into the Mac's Photos library,
which iCloud Photos then syncs to the iPhone.

## What is copied

A dive qualifies when all of these hold (`backend/app/services/photos_mirror.py`):

- it is a published session clip whose diver **or** synchro partner is the
  primary diver (`divers.is_primary_user`, exactly one active row);
- it never came from a Mac Photos library (no `photos_asset_agent_identities`
  row, `synced_at` null);
- its session recording is still in B2 (`ready`, not deleted, ETag known).

Lineups and private dives are included. Other divers' clips never are, which
keeps the mirror consistent with [Photos cleanup](PHOTOS_CLEANUP_PERMISSIONS.md).
Measured on 2026-12-09: 110 clips from 9 sessions, about 12 minutes, about 1.7 GB.

## How a clip is made

The Mac re-cuts the clip from the **original session recording**, not from the
app's web clip (H.264 SDR, metadata stripped, ≤ 250 MB). It uses a stream copy:
no re-encode, so HEVC 10-bit HLG and the Dolby Vision profile 8 configuration
are kept. The output is MP4 because the MOV muxer drops the Dolby Vision record
(checked with ffmpeg 9 on a real iPhone recording). Input seeking snaps to the
previous keyframe (about every 0.93 s on iPhone footage), so the window gets
`margin_seconds` (1 s) on each side.

Source container metadata is dropped, so GPS never survives. The capture date and
the caption (`101B G/M 3m [SYNC]`) are written as QuickTime keys, and PhotoKit
also sets the creation date explicitly. The asset goes into the `DiveAnalyser`
album. The completion report says whether Photos picked up the caption
(`caption_applied`), because PhotoKit cannot set captions itself.

## Why it never becomes a second dive

The agent ingests every captioned video in Photos, and the server
deduplicates only by Photos UUID or iCloud fingerprint. A copy would therefore
become a new dive without these three guards:

1. **File name.** Every import is named `diveanalyser-mirror-<dive_id>.mp4`.
   Photos keeps the original file name, and `PhotosReader` skips those assets in
   every scan (sync, catalog), even after a crash. Nothing downstream (media
   jobs, B2 dual-write, Photos cleanup) can see a dive that was never created.
2. **Server map.** The reported UUID is stored in `photos_mirror_imports`.
   `/videos/sync` and `/videos/batch` answer "already exists" for it.
3. **Local ledger.** `~/.diveanalyzer/photos-mirror/ledger.json`, keyed by
   dive id. A re-leased dive is reported, not imported again. An interrupted
   import is looked up in Photos by file name before any retry; two matches
   stop the job for an operator.

The copy is a mirror: editing its caption on the iPhone changes nothing in the
app. A clip re-cut later in the app is **not** replaced, because removing from
Photos requires a confirmation dialog.

## Modes (Mac `config.yaml`)

```yaml
photos_mirror:
  mode: off          # off | dry_run | import
  max_total: 5       # import stops after this many clips in all (ledger count)
  interval_seconds: 300
  margin_seconds: 1.0
  album: DiveAnalyser
```

- `dry_run` writes `~/.diveanalyzer/photos-mirror/dry_run_report.json`
  (dive ids, captions, durations). It leases and imports nothing.
- `import` handles one clip per pass and stops at `max_total`. Raise it
  deliberately after checking a lot on the iPhone.

## Rollout

1. Apply `backend/migrations/add_photos_mirror_imports.sql`, then
   `ci/ship.sh server --dry-run` and `ci/ship.sh server`. Video sync tolerates
   a missing table (no copy can exist yet), but the mirror routes need it.
2. `ci/ship.sh mac --dry-run`, then `ci/ship.sh mac`. Mode stays `off`.
3. Check the Photos side on the media Mac: iCloud Photos on, the same Apple ID
   as the iPhone, and enough iCloud storage for about 2 GB.
4. Set `mode: dry_run`, restart the agent, read the report.
5. Set `mode: import` with `max_total: 5`. On the iPhone, check the
   `DiveAnalyser` album: date, HDR badge, caption, playback. Check that no
   new dive appeared in the app.
6. Raise `max_total` (for example to 200) for the backfill. New clips are
   then mirrored as they get published.

## Operations

- Server state: `SELECT status, count(*) FROM photos_mirror_imports GROUP BY 1;`
  `failed` rows stop after 3 attempts. `last_error` holds a short reason.
  To retry, set `status='queued', attempts=0`.
- Mac state: `ledger.json` (above). Do not delete it while imports are in
  progress. It is what keeps the `max_total` count.
- Stop: `mode: off` and restart the agent. Already imported copies stay in
  Photos. Remove them by hand from the `DiveAnalyser` album if needed. Keep
  their server rows, or sync will treat a copy as a new video.
