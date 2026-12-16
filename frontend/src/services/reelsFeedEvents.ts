import { FEED_EVENTS_MAX, FeedError, postFeedEvents, type FeedEvent, type FeedEventKind } from './reelsFeedApi'

type Sender = (events: FeedEvent[], keepalive: boolean) => Promise<void>

export const FEED_FLUSH_MS = 2_000
export const FEED_RETRY_MS = 15_000
const MAX_QUEUED = 300

/** Explicit choices: accepted for an impression even before its first frame. */
const EXPLICIT: ReadonlySet<FeedEventKind> = new Set(['more', 'hide'])

/**
 * The feed's outcome log for one account and visit. Each impression sends
 * each kind at most once. `view` goes first: other playback and social
 * outcomes wait for it and are dropped if the clip never showed. Batches
 * leave every few seconds, at once for an explicit choice, and with the page
 * when it is hidden. Network and server failures keep the batch for a retry
 * (the server ignores duplicates); a refusal (expired or foreign IDs) drops it.
 */
export function createFeedEvents(send: Sender = postFeedEvents) {
  const seen = new Set<string>()
  const viewed = new Set<string>()
  const waiting = new Map<string, FeedEventKind[]>()
  let queue: FeedEvent[] = []
  let timer: ReturnType<typeof setTimeout> | undefined
  let inFlight: Promise<void> | null = null
  let closed = false

  const schedule = (delay: number) => {
    if (closed) return
    if (timer) {
      if (delay > 0) return
      clearTimeout(timer)
    }
    timer = setTimeout(() => {
      timer = undefined
      void flush()
    }, delay)
  }

  const push = (impression: string, kind: FeedEventKind) => {
    queue.push({ impression_id: impression, kind })
    if (queue.length > MAX_QUEUED) queue = queue.slice(-MAX_QUEUED)
  }

  const record = (impression: string, kind: FeedEventKind): boolean => {
    if (closed || !impression) return false
    const key = `${impression}:${kind}`
    if (seen.has(key)) return false
    if (kind !== 'view' && !EXPLICIT.has(kind) && !viewed.has(impression)) {
      const held = waiting.get(impression) ?? []
      if (!held.includes(kind)) held.push(kind)
      waiting.set(impression, held)
      return false
    }
    seen.add(key)
    if (kind === 'view') {
      viewed.add(impression)
      // The view leads its batch: held outcomes follow in the same request.
      push(impression, 'view')
      for (const held of waiting.get(impression) ?? []) {
        if (!seen.has(`${impression}:${held}`)) {
          seen.add(`${impression}:${held}`)
          push(impression, held)
        }
      }
      waiting.delete(impression)
    } else {
      push(impression, kind)
    }
    schedule(EXPLICIT.has(kind) ? 0 : FEED_FLUSH_MS)
    return true
  }

  const drain = async (keepalive: boolean) => {
    while (queue.length) {
      const batch = queue.slice(0, FEED_EVENTS_MAX)
      try {
        await send(batch, keepalive)
      } catch (error) {
        const status = error instanceof FeedError ? error.status : 0
        if (status === 0 || status === 429 || status >= 500) {
          schedule(FEED_RETRY_MS)
          return
        }
      }
      queue = queue.filter(event => !batch.includes(event))
    }
  }

  const flush = (keepalive = false): Promise<void> => {
    if (timer) {
      clearTimeout(timer)
      timer = undefined
    }
    // A caller waiting to request the next page needs the entire drain,
    // including new actions recorded while the first batch was in flight.
    if (keepalive) return drain(true)
    if (!inFlight) inFlight = drain(false).finally(() => { inFlight = null })
    return inFlight
  }

  return {
    record,
    has: (impression: string, kind: FeedEventKind) => seen.has(`${impression}:${kind}`),
    /** Send now (on `online`, on hide of the page). */
    flush,
    /** The page is going away: last chance for the queue to leave. */
    close(deliver: boolean) {
      closed = true
      // Send every remaining batch before teardown. The server deduplicates
      // any in-flight events that were also sent over the normal connection.
      if (deliver) {
        for (let i = 0; i < queue.length; i += FEED_EVENTS_MAX) {
          void send(queue.slice(i, i + FEED_EVENTS_MAX), true).catch(() => {})
        }
      }
      if (timer) clearTimeout(timer)
      timer = undefined
      queue = []
      waiting.clear()
    },
    pending: () => queue.length,
  }
}

export type FeedEvents = ReturnType<typeof createFeedEvents>
