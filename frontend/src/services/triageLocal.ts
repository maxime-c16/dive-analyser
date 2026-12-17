/**
 * One media store and one outbox per signed-in reviewer. They live outside
 * the triage page so downloads and waiting decisions carry on while the
 * reviewer looks elsewhere in the app, and a return to triage is instant.
 */
import { useEffect, useSyncExternalStore } from 'react'
import { getClipTriageCandidate, patchClipCandidate } from './clipTriageApi'
import { clearTriageMediaCaches, createTriageMediaStore, triageMediaCache, type TriageMediaStore } from './triageMedia'
import { createTriageOutbox, type TriageOutbox } from './triageOutbox'
import { canPrefetch } from '../utils/canPrefetch'
import { triageTelemetry } from './triageTelemetry'

let current: { userId: number; media: TriageMediaStore; outbox: TriageOutbox } | null = null

const candidateOf = (url: string) => Number(/\/candidates\/(\d+)\//.exec(url)?.[1]) || null

function storage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

function wakeAll() {
  current?.media.wake()
  current?.outbox.wake()
}

let listening = false
function listen() {
  if (listening || typeof window === 'undefined') return
  listening = true
  window.addEventListener('online', wakeAll)
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') wakeAll()
  })
}

export function triageLocal(userId: number) {
  if (current?.userId === userId) return current
  current?.media.dispose()
  current?.outbox.dispose()
  listen()
  const media = createTriageMediaStore({
    // A slow request must not monopolize the queue while the next clip waits.
    concurrency: canPrefetch() ? 2 : 1,
    openCache: triageMediaCache(userId),
    onFetched: (info) => triageTelemetry.track('media_fetch', {
      candidate_id: candidateOf(info.url),
      data: { bytes: info.bytes, ms: info.ms, attempts: info.attempts, resumed: info.resumed, cached: info.cached },
    }),
  })
  const outbox = createTriageOutbox({
    send: (id, patch, signal) => patchClipCandidate(id, patch, signal),
    read: (id, signal) => getClipTriageCandidate(id, signal),
    storage: storage(),
    storageKey: `clip-triage-outbox:${userId}`,
    onSynced: (op, delayMs) => {
      if (op.attempts > 1 || delayMs > 3_000) {
        triageTelemetry.track('sync', { candidate_id: op.candidateId, data: { kind: op.kind, attempts: op.attempts, delay_ms: delayMs } })
      }
    },
    onFailed: (op, status) => triageTelemetry.track('sync_failed', { candidate_id: op.candidateId, data: { kind: op.kind, status } }),
  })
  current = { userId, media, outbox }
  return current
}

/** Sign-out or account switch: stop transfers and drop persisted video. Waiting decisions stay with their owner. */
export function resetTriageLocal() {
  current?.media.dispose()
  current?.outbox.dispose()
  current = null
  void clearTriageMediaCaches()
}

/** Re-render on every change of a store. */
export function useStoreVersion(store: { subscribe(listener: () => void): () => void; version(): number } | null): number {
  return useSyncExternalStore(
    (listener) => store?.subscribe(listener) ?? (() => {}),
    () => store?.version() ?? 0,
    () => 0,
  )
}

/** Keep these clips local, most urgent first. */
export function useWantedMedia(store: TriageMediaStore | null, urls: readonly string[]) {
  const key = urls.join('\n')
  useEffect(() => {
    store?.want(key ? key.split('\n') : [])
  }, [store, key])
}
