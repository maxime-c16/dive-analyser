import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createFeedEvents, FEED_FLUSH_MS, FEED_RETRY_MS } from './reelsFeedEvents'
import { FeedError, type FeedEvent } from './reelsFeedApi'

const A = 'a'.repeat(32)
const B = 'b'.repeat(32)

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

function sender() {
  const batches: FeedEvent[][] = []
  const send = vi.fn(async (events: FeedEvent[]) => { batches.push(events) })
  return { batches, send }
}

describe('feed events', () => {
  it('sends the view first, then outcomes that waited for it, once each', async () => {
    const { batches, send } = sender()
    const log = createFeedEvents(send)
    expect(log.record(A, 'social')).toBe(false)
    log.record(A, 'view')
    log.record(A, 'view')
    log.record(A, 'social')
    log.record(A, 'complete')
    await vi.advanceTimersByTimeAsync(FEED_FLUSH_MS)
    expect(batches).toEqual([[
      { impression_id: A, kind: 'view' },
      { impression_id: A, kind: 'social' },
      { impression_id: A, kind: 'complete' },
    ]])
  })

  it('drops playback outcomes of a clip that never showed', async () => {
    const { send } = sender()
    const log = createFeedEvents(send)
    log.record(A, 'skip')
    log.record(A, 'replay')
    await vi.advanceTimersByTimeAsync(FEED_FLUSH_MS * 2)
    expect(send).not.toHaveBeenCalled()
  })

  it('accepts hide and more without a view and sends them at once', async () => {
    const { batches, send } = sender()
    const log = createFeedEvents(send)
    log.record(B, 'hide')
    await vi.advanceTimersByTimeAsync(0)
    expect(batches).toEqual([[{ impression_id: B, kind: 'hide' }]])
    log.record(B, 'hide')
    log.record(A, 'more')
    await vi.advanceTimersByTimeAsync(0)
    expect(batches[1]).toEqual([{ impression_id: A, kind: 'more' }])
  })

  it('keeps a batch for a retry after a network or server failure', async () => {
    const send = vi.fn()
      .mockRejectedValueOnce(new FeedError(0))
      .mockRejectedValueOnce(new FeedError(503))
      .mockResolvedValue(undefined)
    const log = createFeedEvents(send)
    log.record(A, 'view')
    await vi.advanceTimersByTimeAsync(FEED_FLUSH_MS)
    expect(log.pending()).toBe(1)
    await vi.advanceTimersByTimeAsync(FEED_RETRY_MS)
    expect(log.pending()).toBe(1)
    await vi.advanceTimersByTimeAsync(FEED_RETRY_MS)
    expect(send).toHaveBeenCalledTimes(3)
    expect(log.pending()).toBe(0)
  })

  it('drops a batch the server refuses (expired or another account’s IDs)', async () => {
    const send = vi.fn().mockRejectedValue(new FeedError(410))
    const log = createFeedEvents(send)
    log.record(A, 'view')
    await vi.advanceTimersByTimeAsync(FEED_FLUSH_MS)
    expect(log.pending()).toBe(0)
    await vi.advanceTimersByTimeAsync(FEED_RETRY_MS)
    expect(send).toHaveBeenCalledTimes(1)
  })

  it('sends at most 50 events per request', async () => {
    const { batches, send } = sender()
    const log = createFeedEvents(send)
    for (let i = 0; i < 60; i++) log.record(i.toString(16).padStart(32, '0'), 'view')
    await vi.advanceTimersByTimeAsync(FEED_FLUSH_MS)
    expect(batches.map(batch => batch.length)).toEqual([50, 10])
  })

  it('sends the rest with keepalive on close, or nothing after an account switch', async () => {
    const { send } = sender()
    const log = createFeedEvents(send)
    log.record(A, 'view')
    log.close(true)
    expect(send).toHaveBeenCalledWith([{ impression_id: A, kind: 'view' }], true)
    expect(log.record(B, 'hide')).toBe(false)

    const other = sender()
    const switched = createFeedEvents(other.send)
    switched.record(A, 'view')
    switched.close(false)
    await vi.advanceTimersByTimeAsync(FEED_FLUSH_MS)
    expect(other.send).not.toHaveBeenCalled()
  })
})

it('waits for feedback added during an in-flight batch before returning to the ranker', async () => {
  const finishes: Array<() => void> = []
  const queue = createFeedEvents(() => new Promise(resolve => finishes.push(resolve)))
  queue.record(A, 'view')
  const first = queue.flush()
  queue.record(A, 'skip')
  const prefetch = queue.flush()
  finishes[0]()
  await vi.advanceTimersByTimeAsync(0)
  expect(finishes).toHaveLength(2)
  expect(queue.pending()).toBe(1)
  finishes[1]()
  await Promise.all([first, prefetch])
  expect(queue.pending()).toBe(0)
})

it('delivers all remaining batches on close', () => {
  const { batches, send } = sender()
  const queue = createFeedEvents(send)
  for (let i = 0; i < 60; i++) queue.record(String(i), 'view')
  queue.close(true)
  expect(batches.map(batch => batch.length)).toEqual([50, 10])
})
