import { parseHlsMode, type HlsMode } from './hlsPlayback'
import { getMediaStatus, getPlaybackUrlFromStatus, getOriginalPlaybackUrl, getPreviewPlaybackUrl } from '../services/mediaApi'

export type MediaPreview = {
  posterUrl: string | null;
  animatedUrl?: string | null;
  thumbUrl?: string | null;
  thumbhash?: string | null;
  videoThumbUrl: string | null;
  playbackUrl: string | null;
  ready: boolean;
  originalPlaybackUrl?: string | null;
  previewPlaybackUrl?: string | null;
  /** Cache rendition of that preview (proxy_720p / proxy_360p): its bitrate. */
  previewRendition?: string | null;
  playbackResolved?: boolean;
  /** Library hint: the durable Light is ledger-ready (role route may start it). */
  startRole?: 'light' | null;
  /** Transform version of that ready Light (sizes the start decision). */
  startLightVersion?: string | null;
  /** Library hint: the clip has adaptive HLS (Apple's player only, or all). */
  startHls?: HlsMode | null;
};

const previewCache = new Map<string, MediaPreview>();
const previewSavedAt = new Map<string, number>();
const PREVIEW_TTL_MS = 60_000;
const NEGATIVE_TTL_MS = 5_000;
let previewGeneration = 0;
const CREATED = { posterUrl: null, videoThumbUrl: null, playbackUrl: null, ready: false } as const;

export function cachedPreview(videoUuid: string): MediaPreview | undefined {
  const cached = previewCache.get(videoUuid);
  if (cached && Date.now() - (previewSavedAt.get(videoUuid) ?? 0) < (cached.ready ? PREVIEW_TTL_MS : NEGATIVE_TTL_MS)) return cached;
  previewCache.delete(videoUuid);
  previewSavedAt.delete(videoUuid);
  return undefined;
}

const BATCH_FLUSH_MS = 50;
const BATCH_MAX = 100;

type PendingEntry = { generation: number; videoUuid: string; resolve: (preview: MediaPreview) => void };
const batchQueue: PendingEntry[] = [];
const inFlight = new Map<string, Promise<MediaPreview>>();
let activeDrain: { generation: number; controller: AbortController } | null = null;
let flushTimer: ReturnType<typeof setTimeout> | null = null;

export function getPreview(videoUuid: string): Promise<MediaPreview> {
  if (!videoUuid) return Promise.resolve({ ...CREATED });
  const cached = cachedPreview(videoUuid);
  if (cached) return Promise.resolve(cached);
  const alreadyRunning = inFlight.get(videoUuid);
  if (alreadyRunning) return alreadyRunning;

  const promise = new Promise<MediaPreview>((resolve) => {
    batchQueue.push({ generation: previewGeneration, videoUuid, resolve });
  });
  inFlight.set(videoUuid, promise);
  scheduleFlush();
  return promise;
}

type StatusShape = {
  animated_url?: string | null
  thumb_url?: string | null
  thumbhash?: string | null
  poster_url?: string | null
  playback_url?: string | null
  preview_rendition?: string | null
  start_role?: string | null
  start_light_version?: string | null
  start_hls?: string | null
  status: string
};

function isGridSafeThumbUrl(url: string | null | undefined): url is string {
  // Grid tiles may only render cheap local web previews. A B2 revision URL
  // (/media/revisions/{id}/play) would mint a playback grant plus B2 HEAD /
  // presigned 302 / HEVC range traffic per visible tile and render black
  // where HEVC is unsupported — so it must never become a tile source.
  return !!url && (url.startsWith('/api/v1/media/cache/') || url.startsWith('/media/cache/signed/'));
}

function previewFromStatus(videoUuid: string, status: StatusShape | undefined): MediaPreview {
  if (!status) {
    return { ...CREATED };
  }
  const playback = status.playback_url || null;
  // Only an explicitly identified local proxy can start before full status.
  // Older batches can also carry originals and still need the single lookup.
  const rendition = status.preview_rendition;
  const resolved = status.status === 'ready' && isGridSafeThumbUrl(playback)
    && (rendition === 'proxy_720p' || rendition === 'proxy_360p');
  return {
    posterUrl: status.poster_url || null,
    animatedUrl: status.animated_url || null,
    thumbUrl: status.thumb_url || null,
    thumbhash: status.thumbhash || null,
    // A ready local web preview doubles as the tile's motion fallback when
    // the poster is missing or its bytes fail to load. The camera original
    // (B2 revision URL) must never become a tile source: it would mint a
    // playback grant plus B2 HEAD / presigned 302 / HEVC range traffic per
    // visible tile and render black where HEVC is unsupported.
    // playbackUrl is retained separately so instant open/swipe can seed the
    // player without waiting for its own status round-trip.
    videoThumbUrl: isGridSafeThumbUrl(playback) ? playback : null,
    playbackUrl: playback,
    ...(resolved ? { playbackResolved: true, previewPlaybackUrl: playback, previewRendition: rendition } : {}),
    startRole: status.start_role === 'light' ? 'light' : null,
    startLightVersion: status.start_light_version ?? null,
    startHls: parseHlsMode(status.start_hls),
    ready: Boolean(status.animated_url || status.thumb_url || status.poster_url || (playback && isGridSafeThumbUrl(playback))),
  };
}

function settle(entry: PendingEntry, preview: MediaPreview) {
  if (entry.generation !== previewGeneration) { entry.resolve({ ...CREATED }); return; }
  previewCache.set(entry.videoUuid, preview);
  previewSavedAt.set(entry.videoUuid, Date.now());
  inFlight.delete(entry.videoUuid);
  entry.resolve(preview);
}

function scheduleFlush() {
  if (flushTimer !== null || activeDrain !== null) return;
  flushTimer = setTimeout(() => {
    flushTimer = null;
    void drainQueue();
  }, BATCH_FLUSH_MS);
}

async function drainQueue() {
  const drain = { generation: previewGeneration, controller: new AbortController() };
  activeDrain = drain;
  try {
    while (batchQueue.length && drain.generation === previewGeneration) {
      await flushChunk(batchQueue.splice(0, BATCH_MAX), drain.controller.signal);
    }
  } finally {
    // An aborted old request may settle after a new account's drain starts.
    if (activeDrain === drain) activeDrain = null;
  }
}

async function flushChunk(entries: PendingEntry[], signal: AbortSignal): Promise<void> {
  let payload: Record<string, StatusShape> | null = null;
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal.addEventListener('abort', abort, { once: true });
  if (signal.aborted) abort();
  const deadline = setTimeout(abort, 12_000);
  try {
    const response = await fetch("/api/v1/media/status/batch", {
      method: "POST",
      signal: controller.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ video_uuids: entries.map(({ videoUuid }) => videoUuid) }),
    });
    if (!response.ok) throw new Error(`media status batch failed: ${response.status}`);
    payload = (await response.json()) as Record<string, StatusShape>;
  } catch {
    // Keep placeholders on transport failure. Never fan a failed batch
    // out into up to 100 individual requests against an overloaded server.
  } finally {
    clearTimeout(deadline);
    signal.removeEventListener('abort', abort);
  }
  if (payload !== null) {
    // The backend answers for every requested uuid; unknown assets report
    // "missing", matching a failed single lookup (also cached, same as the
    // pre-batch behavior so absent renders never stutter).
    for (const entry of entries) {
      settle(entry, previewFromStatus(entry.videoUuid, payload[entry.videoUuid]));
    }
    return;
  }
  for (const entry of entries) {
    if (entry.generation === previewGeneration) inFlight.delete(entry.videoUuid);
    entry.resolve({ ...CREATED });
  }
}

// Resolve untyped playback URLs only for the bounded playback window.
const playbackLookups = new Map<string, Promise<MediaPreview>>()
export function getPreviewForPlayback(videoUuid: string): Promise<MediaPreview> {
  const pending = playbackLookups.get(videoUuid)
  if (pending) return pending
  const epoch = previewGeneration
  const lookup = getPreview(videoUuid).then(async preview => {
    if (!preview.playbackUrl || preview.playbackResolved) return preview
    try {
      const status = await getMediaStatus(videoUuid)
      const playbackUrl = getPlaybackUrlFromStatus(status, true)
      const previewPlaybackUrl = getPreviewPlaybackUrl(status)
      const previewRendition = status.cache_entries?.find(entry => entry.playback_url === previewPlaybackUrl)?.rendition ?? null
      const result = { ...preview, playbackUrl, originalPlaybackUrl: getOriginalPlaybackUrl(status), previewPlaybackUrl, previewRendition, playbackResolved: true, ready: Boolean(playbackUrl) }
      if (epoch === previewGeneration) { previewCache.set(videoUuid, result); previewSavedAt.set(videoUuid, Date.now()); }
      return result
    } catch {
      return preview
    }
  }).finally(() => { if (playbackLookups.get(videoUuid) === lookup) playbackLookups.delete(videoUuid) })
  playbackLookups.set(videoUuid, lookup)
  return lookup
}

export function resetMediaPreviews() {
  previewGeneration++
  activeDrain?.controller.abort()
  activeDrain = null
  previewCache.clear()
  previewSavedAt.clear()
  inFlight.clear()
  playbackLookups.clear()
  if (flushTimer !== null) clearTimeout(flushTimer)
  flushTimer = null
  for (const entry of batchQueue.splice(0)) entry.resolve({ ...CREATED })
}
