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
| Triage preview (720p) | Warm tier `session-previews/<shard>/<name>` in the backbone bucket | Hot cache, 1 GiB LRU budget |

Playback never depends on the cache: published dives play from the
revision-addressed B2 original (`GET /api/v1/media/revisions/{id}/play`
→ 302), triage previews 302 to a presigned warm-tier copy when the hot
file was evicted, and the triage UI falls back to range-seeking the
session video when no preview exists at all.

## Budgets and background work

- `PREVIEW_DISK_BUDGET_BYTES` = 1 GiB (was 3 GiB). `cleanup_previews`
  removes finished/stale previews, then LRU-evicts the oldest local files
  down to budget — uploading each evicted preview to the warm tier first,
  so a working tier makes eviction lossless for triage speed.
- `backfill_missing_b2_previews` (20/pass) uploads live previews missing
  a warm copy; `reclaim_finished_b2_previews` (100/pass, 24 h grace on
  B2 `LastModified`) deletes warm copies nobody will review again.
- `CLIP_ORIGINAL_LOCAL_TTL` = 7 days (was 30).
  `reclaim_b2_backed_clip_originals` (100/pass, 3-day grace) deletes local
  originals whose clip's current revision has a verified PROD B2 replica,
  only when no candidate on the asset is mid-extraction/leased. Eligibility
  is re-checked inside the DELETE itself; files are unlinked after commit.
- `reclaim_orphan_clip_folders` (50/pass, 24 h min age) removes
  `session-clips/cand-*` dirs no cache row references (crashed uploads).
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

- The upload credential needs `PutObject`/`DeleteObject` on the
  `session-previews/` prefix of the backbone bucket. Without it the tier
  stays inactive and loudly logs; nothing else changes.
- Extra B2 cost is ~$0: Class A/B/C calls are free, ~3 GiB of previews is
  ~$0.02/mo storage, and triage egress stays inside the 3× allowance.
- Projected server cache after rollout: ~12 GiB → ~5 GiB (originals
  −4.7 GiB over days, previews −2.1 GiB to budget).
- Verify with: `du -sh media/cache/session-clips media/cache/session-clip-previews`
  and `SELECT triage_status, extraction_status, count(*) FROM session_clip_candidates GROUP BY 1,2`.
