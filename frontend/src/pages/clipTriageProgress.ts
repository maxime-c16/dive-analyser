import type { ReviewPace } from '../services/clipTriageApi'

/** Inputs of the Assign / Details progress bar, all already in ClipTriage state. */
export type QueueProgressInput = {
  tab: string
  /** Clips done in this pass, per tab. */
  triaged: { pending: number; incomplete: number }
  /** Details drafts saved incomplete in this pass (they stay in the queue). */
  deferred: number
  /** Exact queue size from the API's first page, and how many were done then. */
  scopeTotal: { tab: string; value: number; doneBase: number } | null
  /** Fallbacks for older servers without `total`. */
  sessionCounts: { pending: number; incomplete: number } | null
  summary: { pending_count: number; incomplete_count: number } | null
  diverFiltered: boolean
  loadedItems: number
}

/** One owner for the triage progress bar: `{ done, total }` for the active tab. */
export function queueProgress(input: QueueProgressInput): { done: number; total: number } {
  const { tab, triaged, deferred, scopeTotal, sessionCounts, summary, diverFiltered, loadedItems } = input
  if (tab !== 'pending' && tab !== 'incomplete') return { done: 0, total: 0 }
  const done = triaged[tab]
  const pendingDeferred = tab === 'incomplete' ? deferred : 0
  let remaining: number
  if (scopeTotal && scopeTotal.tab === tab) {
    // A deferred draft is already one of the clips processed in this pass.
    remaining = scopeTotal.value - (done - scopeTotal.doneBase)
  } else if (tab === 'pending') {
    remaining = sessionCounts?.pending ?? summary?.pending_count ?? loadedItems
  } else if (diverFiltered) {
    remaining = loadedItems
  } else {
    remaining = (sessionCounts?.incomplete ?? summary?.incomplete_count ?? loadedItems) - pendingDeferred
  }
  return { done, total: Math.max(0, remaining) + done }
}
// Active review time, calibrated on historical decisions (idle tabs excluded).
const DEFAULT_REVIEW_PACE = { pending: 5, incomplete: 25 }

export function estimateReviewSeconds(tab: string, remaining: number, mobile: boolean, pace: ReviewPace): number | null {
  if ((tab !== 'pending' && tab !== 'incomplete') || remaining <= 0) return null
  const seconds = pace[tab]?.[mobile ? 'mobile' : 'desktop']
  return remaining * (seconds && Number.isFinite(seconds) && seconds > 0 ? seconds : DEFAULT_REVIEW_PACE[tab])
}
