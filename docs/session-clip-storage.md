# Session-clip storage: hot cache + B2 warm tier

Server disk (`media-cache`, 12 GiB measured 2026-12-06) was dominated by
Mac-produced session data: `session-clips/` (cut originals, 4.9 GiB) and
`session-clip-previews/` (triage previews, 3.1 GiB). Both are now cached —
not stored — because every byte is durable in B2.

## Where the bytes live

| Data | Durable copy (B2) | Local cache (deb-serv) |
|---|---|---|
| Session recording (full) | `diveanalyzer-sessions` inbox, never deleted | Never copied (ffprobe range-reads only) |
| Cut original (`session-clips/*/original.mp4`) | Backbone bucket, SHA content key, roundtrip-verified before publication | Evictable cache, 7-day TTL, 3-day verified-replica reclaim |
| Cut poster (`session-clips/*/poster.jpg`) | Nowhere — sole copy | Pinned forever (162 MiB total, kept) |
| Triage preview (720p) | Warm tier `session-previews/<shard>/<name>` in the preview bucket | Hot cache, 1 GiB LRU budget |

Playback never depends on the cache: published dives play from the
revision-addressed B2 original (`GET /api/v1/media/revisions/{id}/play`
→ 302), triage previews 302 to a presigned warm-tier copy when the hot
file was evicted, and the triage UI falls back to range-seeking the
session video when no preview exists at all.

## Credentials: the tier needs its own key

The backbone upload key (`B2_UPLOAD_*`) is prefix-locked to `blobs/sha256/`
(see `docs/features/SHARED_SESSIONS.md`) and **cannot** write the
`session-previews/` prefix. The warm tier therefore uses a dedicated
least-privilege credential:

- Settings: `PREVIEW_B2_KEY_ID/SECRET/REGION/ENDPOINT_URL/BUCKET`
  (`app/config.py`), passed through `docker-compose.yml`, sourced from
  `~/.config/diveanalyzer/previews-b2.env` by `ci/ship.sh`.
- Scope the key to the preview bucket (or prefix) with read/list/write/
  delete. Serving presigns with this same key, so the playback key's scope
  is untouched.
- Without it the tier stays inactive and loudly logs; everything behaves
  exactly as before (local-only previews, session-video fallback). No
  partial state: availability URLs are only advertised for keys recorded in
  the local presence manifest, which is written on successful upload/HEAD.

## Budgets and background work

- `PREVIEW_DISK_BUDGET_BYTES` = 1 GiB (was 3 GiB). `cleanup_previews`
  removes finished/stale previews, then LRU-evicts oldest-first from a
  rotating window: a fixed stride of shards per pass (wrap), streaming
  take capped per shard and in total (no sorting of listings, no rescan
  in the loop — a single capped disk_bytes walk gates the pass (~50 ms for
  876 files on prod, early exit when over) and over-eviction is bounded by
  the per-pass limit). Each evicted preview is uploaded to the warm tier
  first, so a working tier makes eviction lossless for triage speed, and
  evicted warm-tier previews are never re-rendered (`next_preview_jobs`
  skips manifest-listed windows instead of handing out duplicate Mac jobs).
- `backfill_missing_b2_previews` (DB page of 50 live candidates per pass,
  id cursor with wrap, ≤100 HEADs, ≤20 uploads) uploads local previews
  missing a warm copy; the presence manifest skips already-tiered files
  without a HEAD. No directory walk at all: the candidate table drives the
  scan, so examined rows, retained rows, the single candidate query, local
  file checks and provider calls are all capped per pass.
  `reclaim_finished_b2_previews` (100/pass, 24 h grace on B2 `LastModified`)
  deletes warm copies nobody will review again, rotating through the listing
  with a StartAfter cursor (wraps on completion) so a capped page can never
  starve later keys.
- `CLIP_ORIGINAL_LOCAL_TTL` = 7 days (was 30).
  `reclaim_b2_backed_clip_originals` (100/pass, 3-day grace, id-cursor
  rotation with wrap) deletes local originals whose exact bytes have a
  verified PROD B2 replica, only when no candidate on the asset is
  mid-extraction/leased. Eligibility — including the byte-level B2 check —
  is evaluated atomically inside the DELETE itself (no selection-side
  uuid/materialization step); files are unlinked after commit.
- `reclaim_orphan_clip_folders` (deletions capped per pass, 24 h min age)
  removes crashed-upload staging folders tracked in the local upload
  journal (written on upload start, discarded on commit or cleanup — so
  only a process crash leaves an entry): no directory walk at all, one
  bounded OR liveness query, folders older than the grace deleted,
  bloated ones quarantined with an operator warning instead of
  auto-deleted.
- All four run inside the session reconciler tick (`session_videos`),
  next to the existing orphan-object and preview cleanups. Every step is
  bounded and fail-closed: no B2 credential, no remote playback, or any
  provider error → local-only behavior, exactly as before.

## Warm-tier presence manifest

`session-clip-previews/.b2tier.json` maps B2 key → upload time so listings
can advertise a preview URL without a HEAD per candidate (mtime-guarded
in-memory cache, atomic replace, advisory only: a stale entry costs one
302 → 404 → the UI's existing session-video fallback).

## Operator notes

- The dedicated preview credential (`PREVIEW_B2_*`, see above) needs
  `PutObject`/`DeleteObject` (+ read/list for HEAD and presigning) on the
  `session-previews/` prefix. Without it the tier stays inactive and loudly
  logs; nothing else changes.
- Extra B2 cost is ~$0: Class A/B/C calls are free, ~3 GiB of previews is
  ~$0.02/mo storage, and triage egress stays inside the 3× allowance.
- Projected server cache after rollout: ~12 GiB → ~5 GiB (originals
  −4.7 GiB over days, previews −2.1 GiB to budget).
- Verify with: `du -sh media/cache/session-clips media/cache/session-clip-previews`
  and `SELECT triage_status, extraction_status, count(*) FROM session_clip_candidates GROUP BY 1,2`.

## Deploy notes

- `docker-compose.yml` only gains `PREVIEW_B2_*` env passthrough (no
  volumes, ports or routing changes). `ci/ship.sh server` recreates the
  backend, which picks the new vars up — then run the proxy action required
  by `docs/REPO_WORKFLOW.md` for any Compose change on deb-serv:
  `docker-compose up -d --force-recreate nginx` (a reload cannot apply new
  mounts; harmless here since none changed, but it keeps both proxies
  pointed at the fresh backend).
- Operator step (one time): create the dedicated key scoped to
  `session-previews/` and write `~/.config/diveanalyzer/previews-b2.env`
  (`PREVIEW_B2_KEY_ID/SECRET/REGION/ENDPOINT_URL/BUCKET`) on deb-serv before
  deploying, otherwise the tier logs inactive and everything stays local.
