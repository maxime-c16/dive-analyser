/**
 * Decision outbox for clip triage.
 *
 * A reviewer's decision is applied on screen at once and sent in the
 * background: the next clip never waits for the network. Changes to one clip
 * go out in order; a lost connection, a timeout or a server error is retried
 * with backoff (immediately when the phone comes back online); only a real
 * refusal (4xx) is reported back. Waiting changes survive a reload.
 *
 * A retried request may reach a server that already applied the first try. If
 * it answers 409 after such an uncertain attempt, the outbox reads the clip
 * and accepts it when it already holds the change.
 */
import type { CandidatePatch, ClipCandidate } from './clipTriageApi'

export type OutboxKind = 'autosave' | 'assign' | 'publish' | 'save_draft' | 'reject' | 'skip' | 'undo'

export type OutboxOp = {
  id: string
  candidateId: number
  patch: CandidatePatch
  kind: OutboxKind
  createdAt: number
  attempts: number
  /** A previous attempt may have reached the server. */
  uncertain: boolean
  serverErrors?: number
}

export type OutboxSender = (candidateId: number, patch: CandidatePatch, signal: AbortSignal) => Promise<ClipCandidate>
export type OutboxReader = (candidateId: number, signal?: AbortSignal) => Promise<ClipCandidate>

export type OutboxOptions = {
  send: OutboxSender
  read: OutboxReader
  storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null
  storageKey?: string | null
  timeoutMs?: number
  backoffMs?: readonly number[]
  parallel?: number
  onSynced?: (op: OutboxOp, delayMs: number) => void
  onFailed?: (op: OutboxOp, status: number | null) => void
}

export type TriageOutbox = {
  /** Queue a change; resolves with the server's clip once it is stored, rejects on refusal. */
  send(candidateId: number, patch: CandidatePatch, kind: OutboxKind): Promise<ClipCandidate>
  pending(): readonly OutboxOp[]
  /** Clips with a waiting decision (not just field autosaves). */
  decidedIds(): Set<number>
  failures(): number
  subscribe(listener: () => void): () => void
  version(): number
  wake(): void
  /** Wait until nothing is queued, or the timeout passes. */
  settle(timeoutMs: number): Promise<boolean>
  dispose(): void
}

type Waiter = { resolve: (clip: ClipCandidate) => void; reject: (error: unknown) => void }

const DEFAULT_BACKOFF = [1_000, 2_000, 4_000, 8_000, 15_000] as const
/** A server that keeps failing the same change is refusing it, not flaking. */
const MAX_SERVER_ERRORS = 8

function statusOf(error: unknown): number | null {
  const status = (error as { response?: { status?: unknown } })?.response?.status
  return typeof status === 'number' ? status : null
}

function retryable(status: number | null): boolean {
  return status == null || status === 408 || status === 425 || status === 429 || status >= 500
}

/** Trim bounds are stored rounded to 0.01 s; smaller differences are noise. */
const TRIM_TOLERANCE_S = 0.011

const sameModifiers = (want: unknown, have: unknown) => {
  const set = (value: unknown) => [...new Set(Array.isArray(value) ? (value as string[]) : [])].sort().join(',')
  return set(want) === set(have)
}

/**
 * Whether the clip already reflects everything the change asked for. Every
 * CandidatePatch field must be checked here: a field the clip cannot show back
 * counts as not applied, so the change is reported instead of silently dropped.
 */
export function patchApplied(patch: CandidatePatch, clip: ClipCandidate): boolean {
  for (const key of Object.keys(patch) as (keyof CandidatePatch)[]) {
    const want = patch[key]
    if (want === undefined) continue
    const have = (clip as unknown as Record<string, unknown>)[key] ?? null
    switch (key) {
      case 'skip':
        if (want && !clip.skipped_at) return false
        break
      case 'confirm_publish':
        if (want ? clip.dive_id == null && !clip.publish_requested : clip.publish_requested) return false
        break
      case 'auto_op':
      case 'auto_key':
        break
      case 'auto_assigned':
        if (Boolean(want) !== Boolean(clip.auto_assigned)) return false
        break
      case 'published_dive_id':
        if (clip.dive_id !== want) return false
        break
      case 'trimmed_start_s':
      case 'trimmed_end_s': {
        if (want === null) {
          if (have !== null) return false
          break
        }
        const effective = key === 'trimmed_start_s' ? clip.effective_start_s : clip.effective_end_s
        let target = want as number
        if (key === 'trimmed_end_s' && clip.video_duration_seconds != null) target = Math.min(target, clip.video_duration_seconds)
        if (typeof effective !== 'number' || Math.abs(effective - target) > TRIM_TOLERANCE_S) return false
        break
      }
      case 'additional_diver_ids':
        // Extra divers get their own clips; this one cannot show them back.
        if ((want as number[]).length) return false
        break
      case 'modifiers':
        if (!sameModifiers(want, have)) return false
        break
      case 'dive_code':
        if (String(want ?? '').toUpperCase() !== String(have ?? '').toUpperCase()) return false
        break
      case 'triage_status':
      case 'reject_reason':
      case 'diver_id':
      case 'sync_partner_id':
      case 'height':
      case 'platform_type':
      case 'performance':
      case 'phase1_performance':
      case 'phase2_performance':
      case 'partner_performance':
      case 'notes':
      case 'visibility':
        if ((want ?? null) !== have) return false
        break
      default: {
        // A new CandidatePatch field must be handled above.
        const unknown: never = key
        void unknown
        return false
      }
    }
  }
  return true
}

function newId(): string {
  try {
    return crypto.randomUUID()
  } catch {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
  }
}

export function createTriageOutbox(options: OutboxOptions): TriageOutbox {
  const timeoutMs = options.timeoutMs ?? 20_000
  const backoff = options.backoffMs ?? DEFAULT_BACKOFF
  const parallel = Math.max(1, options.parallel ?? 2)
  const storage = options.storage ?? null
  const storageKey = options.storageKey ?? null
  let ops: OutboxOp[] = []
  const waiters = new Map<string, Waiter[]>()
  const running = new Map<string, AbortController>()
  const retryAt = new Map<number, number>()
  let timer: ReturnType<typeof setTimeout> | null = null
  const listeners = new Set<() => void>()
  let revision = 0
  let failed = 0
  let disposed = false

  const save = () => {
    if (!storage || !storageKey) return
    try {
      if (ops.length) storage.setItem(storageKey, JSON.stringify(ops))
      else storage.removeItem(storageKey)
    } catch {
      // Storage full or blocked: the queue still works for this visit.
    }
  }

  const notify = () => {
    revision += 1
    save()
    for (const listener of [...listeners]) listener()
  }

  if (storage && storageKey) {
    try {
      const stored = JSON.parse(storage.getItem(storageKey) ?? '[]')
      if (Array.isArray(stored)) {
        // A reload may have cut an attempt short: treat every restored change as uncertain.
        ops = stored
          .filter((op) => op && Number.isInteger(op.candidateId) && op.patch && typeof op.id === 'string')
          .map((op) => ({ ...op, uncertain: true }))
      }
    } catch {
      ops = []
    }
  }

  const settleOp = (op: OutboxOp, outcome: { clip?: ClipCandidate; error?: unknown }) => {
    ops = ops.filter((item) => item.id !== op.id)
    retryAt.delete(op.candidateId)
    const list = waiters.get(op.id) ?? []
    waiters.delete(op.id)
    for (const waiter of list) {
      if (outcome.clip) waiter.resolve(outcome.clip)
      else waiter.reject(outcome.error)
    }
    notify()
  }

  const schedule = () => {
    if (timer) clearTimeout(timer)
    timer = null
    const next = Math.min(...[...retryAt.values()])
    if (Number.isFinite(next)) timer = setTimeout(() => { timer = null; pump() }, Math.max(0, next - Date.now()))
  }

  async function attempt(op: OutboxOp) {
    const controller = new AbortController()
    running.set(op.id, controller)
    op.attempts += 1
    const timeout = setTimeout(() => controller.abort(), timeoutMs)
    try {
      const clip = await options.send(op.candidateId, op.patch, controller.signal)
      options.onSynced?.(op, Date.now() - op.createdAt)
      settleOp(op, { clip })
    } catch (error) {
      if (disposed) return
      const status = statusOf(error)
      if (status === 409 && op.uncertain) {
        try {
          const clip = await options.read(op.candidateId, controller.signal)
          if (patchApplied(op.patch, clip)) {
            options.onSynced?.(op, Date.now() - op.createdAt)
            settleOp(op, { clip })
            return
          }
        } catch (readError) {
          // Unsure whether the change landed: check again later, within the same server-error cap.
          const readStatus = statusOf(readError)
          if (readStatus != null && readStatus >= 500) op.serverErrors = (op.serverErrors ?? 0) + 1
          if (retryable(readStatus) && (op.serverErrors ?? 0) < MAX_SERVER_ERRORS) {
            retryAt.set(op.candidateId, Date.now() + backoff[Math.min(op.attempts - 1, backoff.length - 1)])
            notify()
            return
          }
        }
      }
      if (status != null && status >= 500) op.serverErrors = (op.serverErrors ?? 0) + 1
      if (retryable(status) && (op.serverErrors ?? 0) < MAX_SERVER_ERRORS) {
        op.uncertain = true
        retryAt.set(op.candidateId, Date.now() + backoff[Math.min(op.attempts - 1, backoff.length - 1)])
        notify()
        return
      }
      failed += 1
      options.onFailed?.(op, status)
      settleOp(op, { error })
    } finally {
      clearTimeout(timeout)
      running.delete(op.id)
      if (!disposed) {
        schedule()
        pump()
      }
    }
  }

  function pump() {
    if (disposed) return
    const now = Date.now()
    const seen = new Set<number>()
    for (const op of ops) {
      if (running.size >= parallel) break
      if (seen.has(op.candidateId)) continue
      seen.add(op.candidateId)
      // Changes to one clip go out strictly in order.
      if ([...running.keys()].some((id) => ops.find((item) => item.id === id)?.candidateId === op.candidateId)) continue
      if ((retryAt.get(op.candidateId) ?? 0) > now) continue
      void attempt(op)
    }
    schedule()
  }

  const outbox: TriageOutbox = {
    send(candidateId, patch, kind) {
      if (disposed) return Promise.reject(new Error('Triage outbox closed'))
      const promise = new Promise<ClipCandidate>((resolve, reject) => {
        const tail = [...ops].reverse().find((op) => op.candidateId === candidateId)
        // Fold field edits that have not left yet into the next change to the same clip.
        // An automatic assignment travels alone, on its own route: it must not absorb them.
        if (tail && tail.kind === 'autosave' && !running.has(tail.id) && patch.auto_assigned === undefined) {
          tail.patch = { ...tail.patch, ...patch }
          tail.kind = kind
          waiters.get(tail.id)?.push({ resolve, reject })
          return
        }
        const op: OutboxOp = { id: newId(), candidateId, patch, kind, createdAt: Date.now(), attempts: 0, uncertain: false }
        ops = [...ops, op]
        waiters.set(op.id, [{ resolve, reject }])
      })
      notify()
      pump()
      return promise
    },
    pending: () => ops,
    decidedIds() {
      const last = new Map<number, OutboxKind>()
      for (const op of ops) if (op.kind !== 'autosave') last.set(op.candidateId, op.kind)
      return new Set([...last].filter(([, kind]) => kind !== 'undo').map(([id]) => id))
    },
    failures: () => failed,
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    version: () => revision,
    wake() {
      retryAt.clear()
      pump()
    },
    settle(limitMs) {
      if (!ops.length) return Promise.resolve(true)
      return new Promise((resolve) => {
        const done = (value: boolean) => {
          clearTimeout(limit)
          listeners.delete(check)
          resolve(value)
        }
        const check = () => {
          if (!ops.length) done(true)
        }
        const limit = setTimeout(() => done(false), limitMs)
        listeners.add(check)
      })
    },
    dispose() {
      disposed = true
      if (timer) clearTimeout(timer)
      for (const controller of running.values()) controller.abort()
      listeners.clear()
      // Nobody waits past sign-out; the stored changes go out on the owner's next visit.
      const closed = new Error('Triage outbox closed')
      for (const list of waiters.values()) for (const waiter of list) waiter.reject(closed)
      waiters.clear()
    },
  }
  // Resume whatever a previous visit left behind.
  if (ops.length) queueMicrotask(pump)
  return outbox
}
