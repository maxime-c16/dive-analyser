import { API_URL } from './api'

/** One reviewer action in clip triage. `data` stays small (the server truncates past 2 KB). */
export type TriageEvent = {
  seq: number
  at: number
  event: string
  candidate_id?: number | null
  session_id?: number | null
  data?: Record<string, unknown>
}

const BATCH = 20
const MAX_QUEUED = 200
const FLUSH_MS = 5000

type Sender = (body: string, keepalive: boolean) => Promise<boolean>

const fetchSender: Sender = async (body, keepalive) => {
  const response = await fetch(`${API_URL}/api/v1/clip-triage/events`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    keepalive,
    body,
  })
  // A 4xx will not improve on retry; only network and server errors keep the events.
  return response.ok || (response.status >= 400 && response.status < 500)
}

function newClientSession(): string {
  try {
    return crypto.randomUUID()
  } catch {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
  }
}

/**
 * Buffered, best-effort event log: batches every few seconds and on page hide,
 * retries failed batches (the server ignores duplicates), never throws.
 */
export function createTriageTelemetry(send: Sender = fetchSender, enabled = import.meta.env.MODE !== 'test') {
  const clientSession = newClientSession()
  let seq = 0
  let queue: TriageEvent[] = []
  let timer: ReturnType<typeof setTimeout> | undefined
  let sending = false

  const flush = async (keepalive = false) => {
    if (timer) clearTimeout(timer)
    timer = undefined
    if (sending && !keepalive) return
    while (queue.length) {
      const batch = queue.slice(0, BATCH)
      sending = true
      let ok = false
      try {
        ok = await send(JSON.stringify({ client_session: clientSession, events: batch }), keepalive)
      } catch {
        ok = false
      } finally {
        sending = false
      }
      if (!ok) {
        schedule(FLUSH_MS * 6)
        return
      }
      queue = queue.filter((event) => !batch.includes(event))
    }
  }

  function schedule(delay = FLUSH_MS) {
    if (!timer) timer = setTimeout(() => void flush(), delay)
  }

  const track = (event: string, fields: Omit<TriageEvent, 'seq' | 'at' | 'event'> = {}) => {
    if (!enabled) return
    queue.push({ seq: seq++, at: Date.now(), event, ...fields })
    if (queue.length > MAX_QUEUED) queue = queue.slice(-MAX_QUEUED)
    if (queue.length >= BATCH) void flush()
    else schedule()
  }

  if (enabled && typeof window !== 'undefined') {
    window.addEventListener('pagehide', () => void flush(true))
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') void flush(true)
    })
  }

  return { track, flush, clientSession }
}

export const triageTelemetry = createTriageTelemetry()
