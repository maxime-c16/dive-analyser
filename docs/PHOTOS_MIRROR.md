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
(checked with ffmpeg 9 and with the media Mac's ffmpeg 8.1 on a real iPhone recording). Input seeking snaps to the
previous keyframe (about every 0.93 s on iPhone footage), so the window gets
`margin_seconds` (1 s) on each side.

Source container metadata is dropped. Only what we choose is written back.

## What Photos shows

Built on the server (`backend/app/services/photos_mirror_metadata.py`):

| Field | Example | Written by |
|---|---|---|
| Title | `5231D · Arrière 1½ salto ½ vrille libre · 3 m` | file + AppleScript |
| Caption | `5231D G/M 3m SYNC` then `Envol G · Entrée M · DD 2,0 · Synchro avec X · notes` | file + AppleScript |
| Keywords | `DiveAnalyser, Vrille, Libre, 3 m, Note G, Synchro` | file + AppleScript |
| Favorite ♥ | perfect dive (P), or first G/P of that code at that height | PhotoKit |
| Date | dive time in the recording | file + PhotoKit |
| Location | the GPS position of the session recording itself | file + PhotoKit |
| Album | `DiveAnalyser` | PhotoKit |

The caption's first line keeps the `101B G/M 3m` format of every other dive in
the library. French names come from the dive code. Unusual codes fall back to
the FINA English name. The GPS position is read from the recording **on the
Mac** and never reaches the server or the app, which keep stripping it.

PhotoKit cannot write text, so the title, caption and keywords are written into
the file (Photos may read them on import) and then set and read back through
Photos' AppleScript. That needs the **Automation** permission once: the first
import shows « python wants to control Photos » on the Mac's screen. Click OK
through Screen Sharing, and unlock the session first if Photos cleanup locked
it. Until then imports still succeed, `last_error` says
`applescript_not_allowed`/`applescript_timeout`, and the text is retried
every hour.

**Corrections.** When a dive changes in the app (grade, code, notes, DD), the
next pass sees that its metadata fingerprint changed. The Mac then updates the
copy's title, caption, keywords and favorite. Limit: a favorite that depends
on *another* dive (an earlier success added later) is refreshed only when this
dive itself changes.

**Edits made on the iPhone.** Editing a copy's caption on the iPhone corrects
the dive in the app:

- Line 1 (`101B G/M 3m`) is read like any iPhone caption. It sets the code,
  the rating and the height. `SYNC` changes nothing.
- On the following lines, the parts the app writes itself (`Envol G`,
  `Entrée M`, `DD 2,0`, `Synchro avec …`) are ignored. The rest becomes the
  note.
- Only what changed on the iPhone is applied. It goes through the triage
  correction path, so the DD and synchro letters follow, and the app's own
  permissions apply. A synchro partner's dive is corrected only if the app
  would let the video owner correct it.
- The most recent edit wins. If the app's text also changed since it was last
  written to Photos, and that change is newer than the iPhone edit, the app
  keeps its version.
- After any edit, the copy is rewritten in the app's format. A caption whose
  first line is not a rated dive, or an edit the app refuses, is rewritten
  from the app. The iPhone then shows what the app holds.
- Deleting a copy in Photos changes nothing in the app, and the copy is not
  imported again.

The Mac reads its copies' captions every 10 minutes, after iCloud has
brought the edit over from the iPhone. It reports those that differ from the
last caption it wrote or saw (`caption_seen` in the ledger). An update job
never overwrites an edit that has not been reported yet: it is deferred with
`edited_in_photos`, and the edit goes to the server first. The write itself
re-checks the caption in the same Photos call, so an edit arriving between
the check and the write is not overwritten either. Without a known
caption (the first text write failed, the copy predates the scan, or the
ledger lost it, in which case the update job records the copy again), any
caption other than the text about to be written counts as an edit. The server
then decides it by most recent wins, as if the app had changed.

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

A clip re-cut later in the app is **not** replaced, because removing from
Photos requires a confirmation dialog.

## Modes (Mac `config.yaml`)

```yaml
photos_mirror:
  mode: "off"        # off | dry_run | import (a bare off is read as off too)
  max_total: 5       # import stops after this many clips in all (ledger count)
  interval_seconds: 300
  margin_seconds: 1.0
  album: DiveAnalyser
```

- `dry_run` writes `~/.diveanalyzer/photos-mirror/dry_run_report.json`
  (dive ids, captions, durations). It leases and imports nothing. `total`
  counts every pending clip; the item list holds the first 500
  (`POST /preview` takes an `offset` for the rest).
- `import` handles one clip per pass and stops at `max_total`. Raise it
  deliberately after checking a lot on the iPhone.

## Shared albums (another diver's clips)

A diver's clips can also go to an **iCloud shared album**, for example the
album « King Louis » for Louis (diver 41). Apple offers no API that adds to a
shared album: PhotoKit refuses it, Photos' AppleScript does not see shared
albums, and Shortcuts' "Post to Shared Album" is hidden on macOS (iPhone only
as a share sheet). The media Mac's Photos on macOS 15 does not even show
albums created recently on iOS. So the Mac posts through **iCloud.com**: a
headless Chromium (Playwright) with a saved iCloud session uploads the clip to
the album, adds the comment, then reloads the page to check both
(`mac-agent/tools/post_shared_album/`).

What changes compared with the library copy:

- target `shared:<diver_id>`: that diver's published app-only clips, as diver
  or synchro partner, **public dives only** (a shared album is seen by other
  people). A synchro with the primary diver goes to both places.
- the clip is cut the same way, but the file carries only its date and
  location. The text goes into the post's comment: the French title, then
  the usual caption.
- a post is made once and never updated: no correction or iPhone edit flows
  for shared album posts, and nothing is ever removed from the album.
- its own ledger and cap: `~/.diveanalyzer/photos-mirror/shared-<diver_id>/`.
  Until the album has a clip, its exact bytes wait in `pending/` and a retry
  hands the same file again; the poster keeps a receipt per album and file,
  so a post that reached iCloud is resumed (comment, check), never re-sent.
- an expired iCloud session defers the job (`icloud_login_required`) without
  using an attempt. Renew it once, screen unlocked:
  `ssh diveanalyzer-mac '/Users/Shared/services/data/diveanalyzer/scratch/post_shared_album/post_shared_album --login'`
  and sign in to Apple in the Chrome window on the Mac.

```yaml
photos_mirror:
  mode: import
  shared_albums:
    - diver_id: 41
      album: King Louis
      command: [/Users/Shared/services/data/diveanalyzer/scratch/post_shared_album/post_shared_album,
                "{video}", "{comment}", "{album}"]
      max_total: 5      # raise after checking the first posts
```

A Shortcut (`shortcut: <name>`, given the clip then the comment file) is
still accepted instead of `command` for a Mac where that action exists.

Apply `backend/migrations/add_photos_mirror_targets.sql` before the server
that ships this. If the server ignores the target (an older backend), the
Mac refuses the job rather than post someone else's clip.

## Rollout

1. Apply `backend/migrations/add_photos_mirror_imports.sql`, then
   `ci/ship.sh server --dry-run` and `ci/ship.sh server`. Video sync tolerates
   a missing table (no copy can exist yet), but the mirror routes need it.
2. `ci/ship.sh mac --dry-run`, then `ci/ship.sh mac`. Mode stays `off`.
3. Check the Photos side on the media Mac: iCloud Photos on, the same Apple ID
   as the iPhone, and enough iCloud storage for about 2 GB.
4. Set `mode: dry_run`, restart the agent, read the report.
5. Set `mode: import` with `max_total: 5`. Allow the Automation dialog on the
   Mac (see above). On the iPhone, check the `DiveAnalyser` album: date,
   HDR badge, title, caption, keywords, ♥, map position, playback. Check that
   no new dive appeared in the app.
6. Raise `max_total` (for example to 200) for the backfill. New clips are
   then mirrored as they get published.

## Operations

- Server state: `SELECT status, metadata_sha256 IS NOT NULL AS text_ok, count(*) FROM photos_mirror_imports GROUP BY 1, 2;`
  `failed` rows stop after 3 attempts. `last_error` holds a short reason.
  To retry, set `status='queued', attempts=0`.
- Mac state: `ledger.json` (above). Do not delete it while imports are in
  progress. It is what keeps the `max_total` count.
- Stop: `mode: off` and restart the agent. Already imported copies stay in
  Photos. Remove them by hand from the `DiveAnalyser` album if needed. Keep
  their server rows, or sync will treat a copy as a new video.
