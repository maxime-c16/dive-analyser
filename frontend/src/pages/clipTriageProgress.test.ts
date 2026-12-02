import { expect, it } from 'vitest'
import { queueProgress, type QueueProgressInput } from './clipTriageProgress'

const base: QueueProgressInput = {
  tab: 'incomplete', triaged: { pending: 0, incomplete: 0 }, deferred: 0, scopeTotal: null,
  sessionCounts: null, summary: { pending_count: 9, incomplete_count: 7 }, diverFiltered: false, loadedItems: 3,
}

it('uses the exact scope total and counts only work done since it was loaded', () => {
  const input = { ...base, triaged: { pending: 0, incomplete: 5 }, scopeTotal: { tab: 'incomplete', value: 12, doneBase: 2 } }
  expect(queueProgress(input)).toEqual({ done: 5, total: 14 })  // 12 - 3 done since load = 9 left
  // A saved incomplete draft counts once (it is already in `done`).
  expect(queueProgress({ ...input, deferred: 2 })).toEqual({ done: 5, total: 14 })
})

it('ignores a total loaded for another tab and falls back to counts', () => {
  const input = { ...base, tab: 'pending', triaged: { pending: 2, incomplete: 0 }, scopeTotal: { tab: 'incomplete', value: 12, doneBase: 0 } }
  expect(queueProgress(input)).toEqual({ done: 2, total: 11 })
  expect(queueProgress({ ...input, sessionCounts: { pending: 4, incomplete: 1 } })).toEqual({ done: 2, total: 6 })
})

it('has no bar outside Assign and Details', () => {
  expect(queueProgress({ ...base, tab: 'recent' })).toEqual({ done: 0, total: 0 })
})
