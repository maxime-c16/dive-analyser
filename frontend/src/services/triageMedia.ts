/**
 * Local-first media for clip triage.
 *
 * Triage never streams a clip it is about to show. Each review preview (a few
 * MB) is downloaded whole, in queue order, into a Blob that the <video> plays
 * from memory: once a clip is ready, playback, loops and seeks cannot stall
 * on the network. Downloads resume with a Range request after a dropout
 * instead of starting over, back off while the phone is offline, and never
 * retry a preview the server no longer has (404). Finished files are also put
 * in Cache Storage so a reload, or a tunnel, does not throw them away.
 *
 * A preview evicted to the warm tier answers with a redirect to B2. Script
 * reads of B2 would need CORS on the bucket, which playback deliberately does
 * not require (docs/architecture/EXTERNAL_ACCESS_V1.md), so the store does
 * not follow redirects: such a clip is marked 'remote' at once and the
 * player streams it through the same route -> 302 -> B2 path as before.
 */

/** 'remote': the server redirects to storage the page may not read; stream it instead. */
export type MediaStatus = 'queued' | 'loading' | 'ready' | 'missing' | 'failed' | 'remote'

export type MediaEntry = Readonly<{
  url: string
  status: MediaStatus
  /** Bytes received so far (kept across retries). */
  loaded: number
  total: number | null
  /** blob: URL once ready. */
  objectUrl: string | null
  attempts: number
  /** True while the last attempt failed and the next one waits (offline or backing off). */
  waiting: boolean
}>

export type MediaFetchInfo = {
  url: string
  bytes: number
  ms: number
  attempts: number
  resumed: boolean
  cached: boolean
}

type CacheLike = Pick<Cache, 'match' | 'put' | 'delete' | 'keys'>

export type TriageMediaOptions = {
  fetchImpl?: typeof fetch
  /** Persistent copy; null disables it. */
  openCache?: (() => Promise<CacheLike | null>) | null
  concurrency?: number
  /** Abort and resume an attempt that received no byte for this long. */
  stallMs?: number
  backoffMs?: readonly number[]
  /** Finished files kept in memory after they leave the wanted list (undo, going back). */
  keepReady?: number
  /** Persistent entries kept; the oldest go first. */
  maxCached?: number
  /**
   * Video bytes held in memory at most (finished files and partial downloads).
   * The current clip always loads; clips further ahead wait for room, and
   * older finished files are freed first.
   */
  maxBytes?: number
  /** Zero-byte attempts in a row, while online, before giving up (e.g. a blocked redirect). */
  maxEmptyAttempts?: number
  /**
   * Follow redirects (to storage that allows this page to read it). Off by
   * default: a redirect then marks the file 'remote' at once.
   */
  followRedirects?: boolean
  /** A file larger than this is left to streaming ('remote') instead of memory. */
  maxFileBytes?: number
  onFetched?: (info: MediaFetchInfo) => void
  isOnline?: () => boolean
  createObjectURL?: (blob: Blob) => string
  revokeObjectURL?: (url: string) => void
}

type Entry = {
  url: string
  status: MediaStatus
  loaded: number
  total: number | null
  objectUrl: string | null
  attempts: number
  emptyAttempts: number
  waiting: boolean
  chunks: Uint8Array[]
  type: string
  running: AbortController | null
  retryTimer: ReturnType<typeof setTimeout> | null
  firstAttemptAt: number | null
  resumed: boolean
  checkedCache: boolean
  preempted: boolean
  /** ETag or Last-Modified of the bytes held, so a resume never splices two files. */
  validator: string | null
  snapshot: MediaEntry | null
}

export type TriageMediaStore = {
  /** Clips the page wants local, most urgent first. Anything else may be dropped. */
  want(urls: readonly string[]): void
  get(url: string | null | undefined): MediaEntry | undefined
  subscribe(listener: () => void): () => void
  version(): number
  /** Retry everything that is waiting now (the network is back). */
  wake(): void
  /** Start over on a failed file (the reviewer asked to retry). */
  retry(url: string): void
  dispose(): void
}

export const TRIAGE_MEDIA_CACHE_PREFIX = 'triage-media-v1'

const DEFAULT_BACKOFF = [500, 1_000, 2_000, 4_000, 8_000] as const
/** ~100 light previews or ~20 legacy ones; the server accepts files up to 40 MiB. */
const DEFAULT_MAX_BYTES = 80 * 1024 * 1024
const CACHE_LOOKUP_MS = 3_000

/** Video files and untyped bytes; never text, HTML or JSON. */
function isMediaType(header: string | null): boolean {
  const type = header?.split(';')[0].trim().toLowerCase()
  return !type || type.startsWith('video/') || type === 'application/octet-stream' || type === 'binary/octet-stream'
}

function contentTotal(response: Response, offset: number): number | null {
  const range = response.headers.get('Content-Range')
  const whole = range ? /\/(\d+)\s*$/.exec(range)?.[1] : null
  if (whole) return Number(whole)
  const length = response.headers.get('Content-Length')
  return length != null && length !== '' ? offset + Number(length) : null
}

export function createTriageMediaStore(options: TriageMediaOptions = {}): TriageMediaStore {
  const fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init))
  const concurrency = Math.max(1, options.concurrency ?? 1)
  const stallMs = options.stallMs ?? 10_000
  const backoff = options.backoffMs ?? DEFAULT_BACKOFF
  const keepReady = options.keepReady ?? 4
  const maxCached = options.maxCached ?? 80
  const maxBytes = options.maxBytes ?? DEFAULT_MAX_BYTES
  const maxEmptyAttempts = options.maxEmptyAttempts ?? 4
  const followRedirects = options.followRedirects ?? false
  const maxFileBytes = options.maxFileBytes ?? Infinity
  const isOnline = options.isOnline ?? (() => typeof navigator === 'undefined' || navigator.onLine !== false)
  const createObjectURL = options.createObjectURL ?? ((blob: Blob) => URL.createObjectURL(blob))
  const revokeObjectURL = options.revokeObjectURL ?? ((url: string) => URL.revokeObjectURL(url))
  let cachePromise: Promise<CacheLike | null> | null = null
  const cache = () => {
    if (!options.openCache) return Promise.resolve(null)
    cachePromise ??= options.openCache().catch(() => null)
    return cachePromise
  }

  const entries = new Map<string, Entry>()
  let wanted: string[] = []
  /** Sizes learned from the server, kept after an entry is freed so it waits for room. */
  const knownSize = new Map<string, number>()
  /** Ready files no longer wanted, oldest first. */
  let retained: string[] = []
  const listeners = new Set<() => void>()
  let revision = 0
  let notifyQueued = false
  let disposed = false

  const notify = () => {
    revision += 1
    if (notifyQueued) return
    notifyQueued = true
    queueMicrotask(() => {
      notifyQueued = false
      for (const listener of [...listeners]) listener()
    })
  }

  const touch = (entry: Entry) => {
    entry.snapshot = null
    notify()
  }

  const create = (url: string): Entry => ({
    url,
    status: 'queued',
    loaded: 0,
    total: null,
    objectUrl: null,
    attempts: 0,
    emptyAttempts: 0,
    waiting: false,
    chunks: [],
    type: 'video/mp4',
    running: null,
    retryTimer: null,
    firstAttemptAt: null,
    resumed: false,
    checkedCache: false,
    preempted: false,
    validator: null,
    snapshot: null,
  })

  const isWanted = (url: string) => wanted.includes(url)
  const rank = (url: string) => {
    const index = wanted.indexOf(url)
    return index === -1 ? Number.MAX_SAFE_INTEGER : index
  }
  /** Bytes an entry holds or is about to hold. */
  const held = (entry: Entry) => {
    if (entry.status === 'ready') return entry.loaded
    if (!entry.running && entry.loaded === 0) return 0
    return Math.max(entry.loaded, entry.total ?? 0)
  }
  /** Bytes an entry needs once downloaded. */
  const needed = (entry: Entry) =>
    entry.status === 'ready' ? entry.loaded : Math.max(entry.loaded, entry.total ?? knownSize.get(entry.url) ?? 0)
  const runningCount = () => [...entries.values()].filter((entry) => entry.running).length

  const drop = (entry: Entry) => {
    entry.running?.abort()
    if (entry.retryTimer) clearTimeout(entry.retryTimer)
    if (entry.objectUrl) revokeObjectURL(entry.objectUrl)
    entries.delete(entry.url)
    retained = retained.filter((url) => url !== entry.url)
  }

  const persist = async (entry: Entry, blob: Blob) => {
    const store = await cache()
    if (!store) return
    try {
      await store.put(entry.url, new Response(blob, { headers: { 'Content-Type': entry.type, 'Content-Length': String(blob.size) } }))
      const keys = await store.keys()
      for (const request of keys.slice(0, Math.max(0, keys.length - maxCached))) await store.delete(request)
    } catch {
      // Quota or private mode: the in-memory copy still works for this visit.
    }
  }

  const finish = (entry: Entry, blob: Blob, cached: boolean) => {
    entry.status = 'ready'
    entry.waiting = false
    entry.total = blob.size
    entry.loaded = blob.size
    entry.chunks = []
    entry.objectUrl = createObjectURL(blob)
    options.onFetched?.({
      url: entry.url,
      bytes: blob.size,
      ms: entry.firstAttemptAt == null ? 0 : Date.now() - entry.firstAttemptAt,
      attempts: entry.attempts,
      resumed: entry.resumed,
      cached,
    })
    if (!cached) void persist(entry, blob)
    if (!isWanted(entry.url)) retain(entry.url)
    trim()
    touch(entry)
  }

  const retain = (url: string) => {
    retained = [...retained.filter((item) => item !== url), url]
    while (retained.length > keepReady) {
      const old = entries.get(retained[0])
      retained = retained.slice(1)
      if (old && !isWanted(old.url)) drop(old)
    }
  }

  /** Stay under the byte budget: older finished files go first, then the least urgent clips ahead. */
  const trim = () => {
    let total = [...entries.values()].reduce((sum, entry) => sum + held(entry), 0)
    while (total > maxBytes && retained.length) {
      const old = entries.get(retained[0])
      retained = retained.slice(1)
      if (old && !isWanted(old.url)) {
        total -= held(old)
        drop(old)
      }
    }
    for (let index = wanted.length - 1; index > 0 && total > maxBytes; index -= 1) {
      const entry = entries.get(wanted[index])
      if (!entry || held(entry) === 0) continue
      total -= held(entry)
      drop(entry)
      entries.set(entry.url, create(entry.url))
    }
  }

  const scheduleRetry = (entry: Entry) => {
    entry.waiting = true
    if (entry.retryTimer) clearTimeout(entry.retryTimer)
    const delay = backoff[Math.min(entry.attempts - 1, backoff.length - 1)] ?? 1_000
    entry.retryTimer = setTimeout(() => {
      entry.retryTimer = null
      pump()
    }, delay)
    touch(entry)
  }

  async function run(entry: Entry) {
    const controller = new AbortController()
    entry.running = controller
    entry.status = 'loading'
    entry.attempts += 1
    entry.firstAttemptAt ??= Date.now()
    touch(entry)
    let watchdog = setTimeout(() => controller.abort(), stallMs)
    const alive = () => {
      clearTimeout(watchdog)
      watchdog = setTimeout(() => controller.abort(), stallMs)
    }
    const startedWith = entry.loaded
    try {
      if (!entry.checkedCache) {
        entry.checkedCache = true
        // A storage lookup that hangs must not hold the only download slot.
        const blob = await Promise.race([
          (async () => {
            const store = await cache()
            const hit = store ? await store.match(entry.url).catch(() => undefined) : undefined
            return hit?.ok ? await hit.blob() : null
          })().catch(() => null),
          new Promise<null>((resolve) => setTimeout(() => resolve(null), CACHE_LOOKUP_MS)),
        ])
        if (disposed || entries.get(entry.url) !== entry) return
        if (blob) {
          if (blob.size > 0) {
            entry.type = blob.type || entry.type
            finish(entry, blob, true)
            return
          }
        }
      }
      const headers: Record<string, string> = {}
      if (entry.loaded > 0 && entry.validator) {
        headers.Range = `bytes=${entry.loaded}-`
        headers['If-Range'] = entry.validator
        entry.resumed = true
      } else if (entry.loaded > 0) {
        entry.chunks = []
        entry.loaded = 0
      }
      const response = await fetchImpl(entry.url, { credentials: 'same-origin', headers, signal: controller.signal, cache: 'no-store', redirect: followRedirects ? 'follow' : 'manual' })
      alive()
      if (response.type === 'opaqueredirect' || (response.status >= 300 && response.status < 400)) {
        entry.status = 'remote'
        entry.waiting = false
        entry.chunks = []
        entry.loaded = 0
        entry.validator = null
        touch(entry)
        return
      }
      if (response.status === 404 || response.status === 410 || response.status === 401 || response.status === 403) {
        // A later retry starts from scratch: never append to bytes of a file we no longer hold.
        entry.status = response.status === 404 || response.status === 410 ? 'missing' : 'failed'
        entry.waiting = false
        entry.chunks = []
        entry.loaded = 0
        entry.validator = null
        touch(entry)
        return
      }
      if (response.status === 416) {
        // Our offset no longer matches the file: start over.
        entry.chunks = []
        entry.loaded = 0
        throw new Error('range')
      }
      if (!response.ok) throw new Error(`http ${response.status}`)
      if (entry.loaded > 0 && response.status !== 206) {
        // The file changed on the server (If-Range missed) or the range was ignored: take the fresh bytes only.
        entry.chunks = []
        entry.loaded = 0
      }
      const total = contentTotal(response, entry.loaded)
      if (entry.loaded > 0 && entry.total != null && total !== entry.total) {
        entry.chunks = []
        entry.loaded = 0
        entry.validator = null
        throw new Error('changed')
      }
      if (entry.loaded === 0) entry.validator = response.headers.get('ETag') ?? response.headers.get('Last-Modified')
      // A page or JSON answer (error page, captive portal) is no video: keep it out of the store.
      if (total != null && total > maxFileBytes || !isMediaType(response.headers.get('Content-Type'))) {
        await response.body?.cancel().catch(() => {})
        entry.status = 'remote'
        entry.waiting = false
        entry.chunks = []
        entry.loaded = 0
        entry.validator = null
        touch(entry)
        return
      }
      entry.type = response.headers.get('Content-Type')?.split(';')[0] || entry.type
      entry.total = total
      if (total != null) {
        knownSize.set(entry.url, total)
        // A file too big for the room left waits until earlier clips are done.
        trim()
        if (entries.get(entry.url) !== entry) return
      }
      const reader = response.body?.getReader()
      if (!reader) {
        const buffer = new Uint8Array(await response.arrayBuffer())
        entry.chunks.push(buffer)
        entry.loaded += buffer.length
      } else {
        // The entire triage page subscribes to this store. Keep byte counts
        // exact, but only repaint progress for the active clip at most 10 Hz.
        let nextProgressAt = 0
        for (;;) {
          const { done, value } = await reader.read()
          if (done) break
          if (!value?.length) continue
          alive()
          entry.chunks.push(value)
          entry.loaded += value.length
          entry.snapshot = null
          const now = performance.now()
          if (entry.url === wanted[0] && now >= nextProgressAt) {
            nextProgressAt = now + 100
            notify()
          }
        }
      }
      if (entry.total != null && entry.loaded < entry.total) throw new Error('short read')
      finish(entry, new Blob(entry.chunks as BlobPart[], { type: entry.type }), false)
    } catch {
      if (disposed || entries.get(entry.url) !== entry) return
      if (entry.preempted || !isWanted(entry.url)) {
        entry.preempted = false
        if (!isWanted(entry.url)) {
          drop(entry)
          return
        }
        entry.status = 'queued'
        entry.waiting = false
        touch(entry)
        return
      }
      const progressed = entry.loaded > startedWith
      // Only failures on a live connection count towards giving up; offline we just wait.
      if (progressed) entry.emptyAttempts = 0
      else if (isOnline()) entry.emptyAttempts += 1
      if (entry.emptyAttempts >= maxEmptyAttempts && isOnline()) {
        entry.status = 'failed'
        entry.waiting = false
        touch(entry)
        return
      }
      entry.status = 'loading'
      scheduleRetry(entry)
    } finally {
      clearTimeout(watchdog)
      if (entry.running === controller) entry.running = null
      if (!disposed) pump()
    }
  }

  function pump() {
    if (disposed) return
    // Look ahead only as far as the byte budget allows; the current clip always loads.
    const candidates: Entry[] = []
    let ahead = 0
    for (const [index, url] of wanted.entries()) {
      const entry = entries.get(url)
      if (!entry) continue
      const need = needed(entry)
      if (index > 0 && ahead + need > maxBytes) break
      ahead += need
      if (entry.status === 'queued' || entry.status === 'loading') candidates.push(entry)
    }
    const startable = candidates.filter((entry) => !entry.running && !entry.retryTimer)
    // The most urgent clip preempts a less urgent download (its bytes are kept).
    const head = candidates[0]
    if (head && !head.running && !head.retryTimer && runningCount() >= concurrency) {
      const victim = [...entries.values()]
        .filter((entry) => entry.running)
        .sort((a, b) => rank(b.url) - rank(a.url))[0]
      if (victim && victim !== head && rank(victim.url) > rank(head.url)) {
        victim.preempted = true
        victim.running?.abort()
      }
    }
    for (const entry of startable) {
      if (runningCount() >= concurrency) break
      void run(entry)
    }
  }

  return {
    want(urls) {
      const next = [...new Set(urls.filter(Boolean))]
      if (next.length === wanted.length && next.every((url, index) => url === wanted[index])) return
      const previous = wanted
      wanted = next
      for (const url of next) {
        if (!entries.has(url)) entries.set(url, create(url))
        retained = retained.filter((item) => item !== url)
      }
      for (const url of previous) {
        if (next.includes(url)) continue
        const entry = entries.get(url)
        if (!entry) continue
        if (entry.status === 'ready') retain(url)
        else if (entry.running) {
          entry.preempted = true
          entry.running.abort()
        }
        else drop(entry)
      }
      // Unwanted partial downloads are dropped once their attempt stops.
      for (const entry of [...entries.values()]) {
        if (!isWanted(entry.url) && entry.status !== 'ready' && !entry.running) drop(entry)
      }
      trim()
      notify()
      pump()
    },
    get(url) {
      if (!url) return undefined
      const entry = entries.get(url)
      if (!entry) return undefined
      entry.snapshot ??= {
        url: entry.url,
        status: entry.status,
        loaded: entry.loaded,
        total: entry.total,
        objectUrl: entry.objectUrl,
        attempts: entry.attempts,
        waiting: entry.waiting,
      }
      return entry.snapshot
    },
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    version: () => revision,
    wake() {
      for (const entry of entries.values()) {
        if (entry.retryTimer) {
          clearTimeout(entry.retryTimer)
          entry.retryTimer = null
        }
      }
      pump()
    },
    retry(url) {
      const entry = entries.get(url)
      if (!entry || (entry.status !== 'failed' && entry.status !== 'missing')) return
      entry.status = 'queued'
      entry.emptyAttempts = 0
      entry.waiting = false
      touch(entry)
      pump()
    },
    dispose() {
      disposed = true
      for (const entry of [...entries.values()]) drop(entry)
      listeners.clear()
    },
  }
}

/** Cache Storage for one signed-in user; null where unavailable (insecure origin, old WebKit). */
export function triageMediaCache(userId: number): (() => Promise<CacheLike | null>) | null {
  if (typeof caches === 'undefined') return null
  return () => caches.open(`${TRIAGE_MEDIA_CACHE_PREFIX}:${userId}`)
}

/** Remove every user's persisted clips (sign-out, account switch). */
export async function clearTriageMediaCaches(): Promise<void> {
  if (typeof caches === 'undefined') return
  try {
    const names = await caches.keys()
    await Promise.all(names.filter((name) => name.startsWith(TRIAGE_MEDIA_CACHE_PREFIX)).map((name) => caches.delete(name)))
  } catch {
    // Storage unavailable: nothing was persisted.
  }
}
