# Library playback regression — 2026-10-08

## Reproduction and observed cause

The real authenticated Library was tested in the shared browser against production, then against a local Vite app using the same backend and videos. A clean checkout at f68454c was served separately for the before recording.

The status API preferred a cloud original even when a small local preview already existed. Original playback requires a redirect/grant (about 2–3 seconds in the captured requests). The viewer created a new native video element on each navigation. The existing fetch warmer deliberately skipped cloud redirects because the bucket does not allow readable cross-origin fetches. Poster warming therefore did not prepare the video decoder or its first frame.

One comparable navigation to dive 2911 presented its first frame after **3,237 ms before**, versus **140 ms after**; playback events were 3,296 ms versus 77 ms. The before capture also stalled around playback seconds 3.28 and 6.48. A prepared return to dive 2912 presented a frame in 56 ms. These are individual observations on this network, not percentile or cold-network guarantees.

The actual 1080p originals decoded video in the shared browser but reported no decoded audio bytes; the local AAC previews decoded audio normally. An intermediate fix repeatedly sought the AAC video to the HQ clock, interrupting its sound about four times per second. The final implementation leaves AAC playback continuous and gently adjusts only the muted HQ clock.

## Behavior shipped on 2026-10-08 (historical)

This section and the round trip below describe the fix as it shipped then. The player has changed since: it now keeps one element that carries picture and sound (see Current browser tests).


- Prepare native preview elements for likely Library opens and a bounded navigation window.
- Start the available local preview while the selected original loads in the background.
- Present HQ only after contiguous full buffering and a matching decoded frame.
- Keep the AAC preview as the soundtrack; pause, seek, speed and mute controls operate across the two elements.
- Retain already presented HQ in the navigation window. A return reuses the same HQ element immediately.
- Allow the temporary release-before-acquire handoff of four idle entries; otherwise the cache could evict incoming HQ just before adoption.
- Abort obsolete media and pending work on authorization reset and window eviction.

A final real-library round trip, dive 2934 → 2926 → 2934, confirmed object identity of the returning 1080p HQ element, active unmuted AAC, and active muted HQ. The low-resolution soundtrack remains hidden. Retention is bounded to the nearby navigation window; distant clips can be evicted to limit browser decoder and media memory.

## Validation at the time (historical)

- Frontend Vitest suite and production TypeScript/Vite build.
- Six Playwright WebKit cases (desktop and iPhone layout), run against a 202×360 AAC preview and a silent 1080×1920 original: startup, automatic HQ transition, continuous AAC, pause/play/speed/mute, prepared next/previous startup, and retained HQ on return.
- Pool regression tests covered the four-entry release-before-acquire case, expiration, authorization cancellation and resource disposal.

## Current browser tests

`frontend/e2e/tests/progressivePlayback.spec.ts` drives the actual ClipViewer and AuthProvider, including React StrictMode, with real HTTP byte ranges and a deliberately delayed (1 s) original/HQ redirect. Each case runs on desktop and iPhone layouts:

- startup from the prepared 720p proxy, Auto's climb to 1080 HQ, one unmuted element with no non-loop seeks, pause/play/speed/mute;
- prepared next/previous startup (the mobile layout uses the feed drag);
- returning to a loaded dive reuses the same HQ element;
- a warmed proxy download records a network speed sample.

Network inputs are explicit. The first three cases record one prior 60 Mbps sample through the app's own `playbackPolicy` module before opening a dive, as an earlier good download would. Loopback transfers are too fast to count as samples, and WebKit reports no media resource timing for video. The player's Auto logic still makes the HQ decision itself. The fourth case serves the proxy slowly (at least 2 s per file) and checks that warming alone records an estimate above zero but below HQ's required headroom. Unit tests in `frontend/src/utils/preparedPlayback.test.ts` cover the sample arithmetic.

In-page timers measure first presented frames from the gesture's own event, so Playwright polling is excluded.

WebKit automation covers its browser engine and mobile layout, not a physical installed iOS PWA. The no-seek check detects the original chopped-audio mechanism (repeated seeks of the sounding element); it is not an acoustic measurement.

Run the fixture against an already running Vite dev app (default `http://127.0.0.1:3000`; set `PLAYBACK_BASE_URL` otherwise):

```sh
cd frontend
npx playwright install webkit
PLAYBACK_PREVIEW_FILE=/absolute/path/preview-720p.mp4 \
PLAYBACK_ORIGINAL_FILE=/absolute/path/hq-1080.mp4 \
npx playwright test --config playwright.playback.config.ts progressivePlayback
```

Without the variables, the files are read from the ignored `frontend/.codex-playback-fixtures/` (`preview.mp4`, `original.mov`). No private media, authentication state, signed URL or dev proxy is committed. Use a 720p H.264 preview at about 1.1 Mbps with AAC, and a matching 1080-wide H.264 HQ file with AAC, both about 9 seconds long. The fixture serves the HQ file as both the HQ derivative and the original; the player keeps a single video element, which carries picture and sound.

Recordings are stored in this T3 thread's attachments, outside git:

- Before: attachment ending `c8bf66ac-b989-4772-9205-55c25689c9d3-mp4.mp4`.
- Progressive playback after: `45a7e5a3-89c6-405b-bebc-e1e14a57318f-mp4.mp4`.
- Final retained-HQ round trip: `4114f6fb-21a6-40af-8cbd-6f2576a7e62b-mp4.mp4`.

Release note: `backend/release-notes/library-instant-hq-playback.json`; requires frontend deployment only, with no migration or worker change.
