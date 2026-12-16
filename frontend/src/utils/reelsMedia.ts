/**
 * Clips the viewer is about to show, downloaded whole and played from memory.
 *
 * Streaming the next clip only when it appears costs a status, a grant, a
 * storage round trip and then a race between the network and playback: on a
 * phone that is a spinner on every swipe. Worse, iOS Safari only preloads
 * metadata for a paused video (WebKit bug 197608), so a "preloaded" neighbor
 * element holds no picture at all. Here the clips around the viewer are
 * fetched whole, in order (next, the one after, previous, …), into Blobs:
 * a swipe lands on bytes already on the phone, and loops, seeks and pauses
 * never touch the network again. Downloads resume after a dropout (Range +
 * If-Range) and stay inside a memory budget (the download store of
 * services/triageMedia).
 *
 * Each clip is keyed by the remote URL the player would stream (role URL,
 * revision URL or local cache file). setMediaSource plays the Blob under that
 * key, so quality menus and revalidation keep working on remote URLs.
 *
 * Durable renditions live on B2 behind a grant redirect. Reading them from
 * script needs the bucket to answer CORS for this origin; where it does not,
 * the first such download fails without a byte and those clips go back to
 * streaming for a while. Same-origin cache files are always read.
 */
import { createTriageMediaStore, type MediaEntry, type TriageMediaStore } from '../services/triageMedia'
import { getDerivativePlaybackUrl, getMediaStatus, getPlaybackUrlFromStatus, getPreviewPlaybackUrl, type MediaStatus } from '../services/mediaApi'
import { NOMINAL_MBPS, getQualityPreference, networkIsWeak, recordThroughput, throughputEstimate } from './playbackPolicy'
import { objectUrlInUse, setLocalMediaResolver } from './hlsPlayback'

/** A clip bigger than this streams instead (an uncut camera original). */
export const MAX_LOCAL_CLIP_BYTES = 40 * 1024 * 1024
/** Memory for clips around the viewer: ~6 HQ clips, ~25 Light or ~80 small previews. */
const MAX_BYTES = 64 * 1024 * 1024
/**
 * Clips banked ahead of the viewer. A good stretch of network (a metro
 * station) fills the bank; tunnels and dead zones then play from it.
 * The byte budget above still bounds what is held.
 */
export const LOCAL_CLIPS_AHEAD = 10
/** On a weak link the bank holds the smallest files: twice as many, for a minute-long tunnel. */
export const LOCAL_CLIPS_AHEAD_WEAK = 20
/** With Save-Data, only the next few clips. */
export const LOCAL_CLIPS_AHEAD_SAVE_DATA = 2
/** Auto downloads HQ ahead only when the link fetches a 6 s HQ clip in ~4 s. */
export const LOCAL_HQ_MBPS = NOMINAL_MBPS.hq * 1.5
const STATUS_TTL_MS = 60_000
/** After storage refused a script read (no CORS), stream those clips this long. */
const REMOTE_RETRY_MS = 5 * 60_000

let store: TriageMediaStore | null = null
const statuses = new Map<string, { at: number; promise: Promise<MediaStatus | null> }>()
/** uuid → the remote URL its local copy is (or will be) keyed by. */
const plans = new Map<string, string>()
let wanted: string[] = []
let generation = 0
let remoteBlockedUntil = 0
/** Storage has let this page read a file: a remote copy is worth waiting for. */
let remoteProven = false
const pendingRevoke = new Set<string>()
/** Copies the player could not decode: those clips stream from now on. */
const broken = new Set<string>()
const listeners = new Set<() => void>()

const sameOrigin = (url: string) => url.startsWith('/api/v1/media/cache/') || url.startsWith('/media/cache/')
const readable = (url: string) => sameOrigin(url) || Date.now() >= remoteBlockedUntil

function notify() {
  for (const listener of [...listeners]) listener()
}

function ensureStore(): TriageMediaStore {
  if (store) return store
  store = createTriageMediaStore({
    openCache: null,
    concurrency: 1,
    followRedirects: true,
    maxFileBytes: MAX_LOCAL_CLIP_BYTES,
    maxBytes: MAX_BYTES,
    keepReady: 4,
    stallMs: 8_000,
    backoffMs: [300, 1_000, 2_000, 4_000],
    maxEmptyAttempts: 2,
    // A blob still shown (or parked in the player pool) is freed once released.
    revokeObjectURL: (objectUrl) => {
      if (objectUrlInUse(objectUrl)) pendingRevoke.add(objectUrl)
      else URL.revokeObjectURL(objectUrl)
    },
    onFetched: ({ bytes, ms, cached }) => {
      if (!cached && bytes >= 400_000 && ms >= 50) recordThroughput((bytes * 8) / ms / 1000)
    },
  })
  store.subscribe(onStoreChange)
  setLocalMediaResolver(localObjectUrl, revokeWhenReleased)
  return store
}

function revokeWhenReleased(objectUrl: string) {
  if (pendingRevoke.delete(objectUrl)) URL.revokeObjectURL(objectUrl)
}

function onStoreChange() {
  // A grant URL that failed without a single byte: storage does not let this
  // page read it. Stream remote clips for a while instead of failing each one.
  for (const url of wanted) {
    const entry = store?.get(url)
    if (entry?.status === 'failed' && entry.loaded === 0 && !sameOrigin(url)) {
      remoteBlockedUntil = Date.now() + REMOTE_RETRY_MS
    }
    if (entry && entry.loaded > 0 && !sameOrigin(url)) remoteProven = true
  }
  notify()
}

function statusOf(uuid: string): Promise<MediaStatus | null> {
  const cached = statuses.get(uuid)
  if (cached && Date.now() - cached.at < STATUS_TTL_MS) return cached.promise
  const promise = getMediaStatus(uuid).catch(() => null)
  statuses.set(uuid, { at: Date.now(), promise })
  return promise
}

/**
 * The rendition to keep on the phone: the viewer's pinned quality, else HQ
 * when the link carries it comfortably, else Light; on a weak link the
 * smallest file (Lite, else the proxy), so more clips fit between stations.
 */
export function planClip(uuid: string, status: MediaStatus): string | null {
  if (status.status !== 'ready') return null
  // The same URLs the player streams, so a copy and its stream share one key.
  const hq = getDerivativePlaybackUrl(status, 'hq')
  const light = getDerivativePlaybackUrl(status, 'light')
  const fallback = getPlaybackUrlFromStatus(status)
  const preference = getQualityPreference()
  if (preference === 'hq') return hq ?? light ?? fallback
  if (preference === 'light') return light ?? fallback
  if (preference === 'preview') return getPreviewPlaybackUrl(status) ?? fallback
  if (preference === 'original') return null // explicit originals stream
  const estimate = throughputEstimate()
  if (hq && estimate !== null && estimate >= LOCAL_HQ_MBPS) return hq
  // A weak link (metro, tunnel) banks the smallest file: more clips ahead.
  if (networkIsWeak()) return getDerivativePlaybackUrl(status, 'lite') ?? getPreviewPlaybackUrl(status) ?? light ?? fallback
  return light ?? fallback
}

/**
 * The clips to keep local, most urgent first (see localClipOrder). Downloads
 * follow that order exactly: a clip waits for the plans of the clips before
 * it, so a quick status for a far clip never jumps ahead of the next one.
 * The clip on screen goes first while its copy is still coming (the player
 * waits for it), keeps a copy it already has, and is otherwise left to stream.
 */
export function wantLocalClips(uuids: readonly string[], showing: string | null = null) {
  const epoch = ++generation
  const s = ensureStore()
  const pendingShowing = showing && localCopyPending(showing) ? showing : null
  const list = [...new Set([pendingShowing, ...uuids].filter((uuid): uuid is string =>
    !!uuid && (uuid !== showing || uuid === pendingShowing || !!localPlaybackKey(uuid))))]
  const decided = new Set<string>()
  const apply = () => {
    if (epoch !== generation) return
    const urls: string[] = []
    for (const uuid of list) {
      if (!decided.has(uuid)) break
      const url = plans.get(uuid)
      if (url && readable(url) && !broken.has(url)) urls.push(url)
    }
    wanted = urls
    s.want(wanted)
    // Storage may allow reads again (CORS added): give refused files one more try.
    for (const url of wanted) {
      const entry = s.get(url)
      if (entry?.status === 'failed' && entry.loaded === 0) s.retry(url)
    }
  }
  for (const uuid of list) {
    const planned = plans.get(uuid)
    // A known plan starts at once; a status may still move an unstarted one to HQ.
    if (planned) decided.add(uuid)
    if (planned && s.get(planned)?.status === 'ready') continue
    void statusOf(uuid).then(status => {
      if (epoch !== generation) return
      decided.add(uuid)
      const plan = status ? planClip(uuid, status) : null
      const current = plans.get(uuid)
      if (status && plan !== current && !(current && (s.get(current)?.loaded ?? 0) > 0)) {
        if (plan) plans.set(uuid, plan)
        else plans.delete(uuid)
      }
      apply()
    })
  }
  apply()
}

function entryFor(uuid: string): MediaEntry | undefined {
  const plan = plans.get(uuid)
  return plan ? store?.get(plan) : undefined
}

/** The remote URL whose bytes are already on the phone for this clip. */
export function localPlaybackKey(uuid: string): string | null {
  const entry = entryFor(uuid)
  return entry?.status === 'ready' && entry.objectUrl && !broken.has(entry.url) ? entry.url : null
}

/** The blob: URL standing in for a remote URL, if its bytes are here. */
export function localObjectUrl(url: string): string | null {
  const entry = store?.get(url)
  return entry?.status === 'ready' && !broken.has(url) ? entry.objectUrl : null
}

/** The player could not decode this copy: stream that file instead, and stop keeping it. */
export function dropLocalCopy(url: string) {
  if (broken.has(url)) return
  broken.add(url)
  wanted = wanted.filter(item => item !== url)
  store?.want(wanted)
  notify()
}

/** A local copy of this clip is on its way: neighbor warming should wait for it. */
export function localCopyPending(uuid: string): boolean {
  const entry = entryFor(uuid)
  if (!entry || !wanted.includes(entry.url) || !readable(entry.url) || broken.has(entry.url)) return false
  if (entry.status !== 'queued' && entry.status !== 'loading') return false
  if (entry.loaded > 0) return true
  // Until storage has let this page read one file, a remote copy may still be
  // refused (no CORS) after its grant: stream rather than wait on it.
  if (!sameOrigin(entry.url) && !remoteProven) return false
  // An attempt failed before any byte (grant or storage trouble): stream, never wait through retries.
  return !entry.waiting && entry.attempts <= 1
}

/**
 * Order to keep clips local in: the next clip, this one, the one after, the
 * previous one, then further ahead. This clip is listed to keep its copy;
 * wantLocalClips never starts a second download of a clip already streaming.
 */
export function localClipOrder<T>(items: readonly T[], index: number): T[] {
  const saveData = Boolean((navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData)
  const ahead = saveData ? LOCAL_CLIPS_AHEAD_SAVE_DATA : networkIsWeak() ? LOCAL_CLIPS_AHEAD_WEAK : LOCAL_CLIPS_AHEAD
  const order = [1, 0, 2, -1, ...Array.from({ length: Math.max(0, ahead - 2) }, (_, i) => i + 3)]
  return order.map(offset => items[index + offset]).filter((item): item is T => item !== undefined)
}

export function subscribeLocalClips(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** Sign-out: drop every copy and lookup. */
export function resetLocalClips() {
  generation++
  store?.dispose()
  store = null
  // No new element gets a copy; one still playing frees it when it lets go.
  setLocalMediaResolver(null, revokeWhenReleased)
  statuses.clear()
  plans.clear()
  wanted = []
  remoteBlockedUntil = 0
  remoteProven = false
  broken.clear()
  for (const objectUrl of [...pendingRevoke]) {
    if (objectUrlInUse(objectUrl)) continue
    pendingRevoke.delete(objectUrl)
    URL.revokeObjectURL(objectUrl)
  }
}
