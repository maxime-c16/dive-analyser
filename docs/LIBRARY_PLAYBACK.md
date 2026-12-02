# Library preview-first playback

The Library player, playback cache, and native preloading window now choose
an existing 720p/360p browser preview ahead of the camera original. A tile's
unresolved playback URL (local cache or cloud) no longer starts a transfer before playback
status can reveal a ready preview. Only rendition-resolved cache entries can
seed playback immediately; native warming skips unresolved results after a
failed detailed status lookup. Tile batches still request posters/status
only; the bounded playback window resolves detailed status once per cache TTL.
Ready nearby previews use native `preload=auto`; original-only speculative
sources retain `preload=metadata`. This remains browser-discretionary preloading.

The player offers an explicit quality button when both preview and original
are available. Original decode failures retain the existing Use Preview action.
A late status response can update available quality without replacing a source
that has presented a frame and is still advertised as ready. Explicit quality
changes and retries re-arm the first-frame cover. Authorization, logout cache
reset, pool bounds, cancellation and obsolete-window eviction stay in place.

This does not create missing previews, tone-map existing HDR files, or fix the
B2 DNS path. Clips with no ready preview retain the existing original fallback.
The ingestion/package and coverage work must supply those missing derivatives;
this change specifically fixes choosing a heavy original despite a ready preview.

## Validation and measurements

The baseline source policy is `origin/master` at
`f146e096192109c2b33feba845690fc78e8fef93`: `full_quality_url` first, including
native warming. Controlled regressions now assert preview selection when both
are present, 360p fallback, explicit original selection, original decode recovery,
blocking an unresolved cloud seed, and preserving an already presented preview.
The native pool test distinguishes preview byte anticipation from conservative
original warming before acquisition.

The T3 collaborative browser ran the actual player against a generated 3 s
H.264 test clip: preview playback succeeded, explicit Original produced the
fixture's intentionally unreadable source, Use Preview recovered playback,
and navigation reached the warmed second clip at readyState 4. The quality
button was inside the viewport and its text fit at 390 x 844 and desktop sizes.
This was desktop-browser mobile layout testing, not an iPhone hardware test.
It establishes behavior, not a production latency before/after.

To reproduce the fixture (no credentials or production writes):

```sh
mkdir -p frontend/node_modules/.cache
ffmpeg -v error -f lavfi -i testsrc2=size=640x360:rate=30 -t 3 \
  -c:v libx264 -pix_fmt yuv420p -movflags +faststart -y \
  frontend/node_modules/.cache/library-preview-synthetic.mp4
npm run dev --prefix frontend -- --host 127.0.0.1 --port 3022 --strictPort
```

Open `http://127.0.0.1:3022/e2e/fixtures/library-player.html`. The development-only
fixture intercepts its own status reads and never enqueues jobs. Its Original
URL is intentionally invalid so recovery can be exercised. Synthetic bytes
are generated locally and must not be committed.

After frontend rollout, compare the same representative clips and network,
separating cold opens, warm opens and next navigation. Record chosen source,
bytes transferred, click-to-presented-frame, buffering stalls, failures,
explicit quality switches, revision, network and sample count. Report median
and p95 over equal independent windows. Keep missing-preview preparation as
a separate measurement. No production after numbers are available before deploy.

Frontend-only rollout through the repository's PR/merge and `ci/ship.sh server`
procedure (dry-run first). No schema, Compose or Mac configuration change is
required by this PR; backend preparation improvements remain in PR #128.

## Local startup and animated tiles (lot 3)

An existing local 720p/360p proxy now starts ahead of durable Light/HQ. Durable
qualities remain explicit choices; status revalidation preserves a presented
local source. No automatic playback swap is attempted. With no local proxy,
durable playback remains the fallback. Covers prefer local thumbs/posters.

Server-generated `animated` WebP tiles respect reduced motion, data saving and
viewport visibility. A static-camera dive clip becomes a chronophotography
strobe trail (`app/services/chrono_tiles.py`): the diver is tracked as the
moving blob that falls furthest after its apex, and every pose from the
approach (3 s before the tracked takeoff) to half a second after entry is
stamped on the empty pool (per-pixel median background). Poses are spaced by
distance travelled, so the flight is dense and the board sparse; older poses
fade back (×0.93 per pose) and keep fading after the last one before the loop
restarts on the empty pool. Only motion near the tracked diver is stamped, so
bystanders stay out. A moving camera, a clip without a detectable fall, or a
sequence shot that cannot fit the byte cap (busy water) falls back to 8 stills sampled evenly from start to end, 500 ms each (session videos
use the same constants). Tiles are at most 80 KB (width steps down
360 → 240 px to fit, then 216/192 px for busy portrait clips). Rendering costs 10–17 s per tile on deb-serv (two
streamed decodes; memory holds blob coordinates, 24 background samples and
the picked poses, never the clip). The per-minute media tick
(`scripts/media_migration.py tick`) builds up to 4 tiles within a 40 s budget
for local sources still missing a `chrono-strobe-v1` tile, one per asset (720p
preferred, then 360p, then an original of at most 64 MB when the asset has no proxy), and drops the asset's older tile so orphan cleanup reclaims it.
Each tick inspects at most two 512-id windows: the newest ids (new uploads
tile within a minute) and one window rotating with the clock, which covers
every id once per `ceil(max_id / 512)` minutes. Proxy generations that cannot
produce a tile get an empty marker file `.animated-failed/<id // 512>/<id>.<checksum>`
under the cache root and are not retried; a tick reads only the shards of the
windows it scans and drops markers whose proxy is gone, replaced or tiled. A
disk-floor stop is transient. A tick-budget stop is retried next tick, unless
the proxy had the whole budget to itself, in which case it is marked failed. Session-detected dives
have no proxy: their short original (at most 64 MB) is the tile source. Other
assets without a local proxy have no tile.

A `TRANSFORM_VERSION` bump makes the whole library pending. Render that backlog
off-server, from a repository checkout on a Mac with ffmpeg and a backend venv
(numpy included), after the new backend is deployed:

```bash
PYTHONPATH=backend python backend/scripts/animated_tiles_remote.py worker \
  --ssh diveanalyzer-server --container dive-analyser-backend-1 --jobs 6
```

The worker walks 512-id windows, pulls proxies through `ssh … docker exec`
as tar streams, renders exactly what the server tick would, and publishes
through the same locked revalidating path; the tick keeps running and a
duplicate is skipped. Restart with `--low <window>` to resume. Existing
session-video tiles are re-timed in place, without re-reading B2, with
`docker exec dive-analyser-backend-1 python scripts/animated_tiles_remote.py retime-sessions`. Disk floor and the original lot design:
[audit lot 3](audits/media-startup-opus/lot3-result.md).
