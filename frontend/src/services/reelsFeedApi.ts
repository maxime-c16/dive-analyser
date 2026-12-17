import { api, API_URL } from './api'
import type { Attempt } from '../utils/attemptPresentation'

/** One proposed clip of the For You feed, with the opaque ID its feedback refers to. */
export type FeedItem = { attempt: Attempt; impression_id: string }
export type FeedPage = { items: FeedItem[]; next_cursor: string | null }
export type FeedEventKind = 'view' | 'skip' | 'replay' | 'complete' | 'social' | 'more' | 'hide'
export type FeedEvent = { impression_id: string; kind: FeedEventKind }
export type FeedPreferences = { recommend_my_dives: boolean }

export const FEED_PAGE_SIZE = 5
export const FEED_EVENTS_MAX = 50

/** A failed feed request: `status` 0 means the network never answered. */
export class FeedError extends Error {
  constructor(readonly status: number) {
    super(`For You request failed (${status})`)
  }
  /** The visit's cursor is older than two hours (or not this account's). */
  get expired() { return this.status === 410 }
  get offline() { return this.status === 0 }
  get forbidden() { return this.status === 401 || this.status === 403 }
}

const ENDPOINT = `${API_URL}/api/v1/reels`

async function send(path: string, init: RequestInit): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`${ENDPOINT}${path}`, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      ...init,
    })
  } catch (error) {
    if ((error as Error)?.name === 'AbortError') throw error
    throw new FeedError(0)
  }
  if (!response.ok) throw new FeedError(response.status)
  return response
}

function validItem(value: unknown): value is FeedItem {
  const item = value as FeedItem
  return Boolean(item && typeof item.impression_id === 'string' && item.attempt && Number.isInteger(item.attempt.id))
}

/**
 * A page of the feed. Plain fetch rather than the shared axios client: a feed
 * read is a POST only to keep the cursor out of URLs and logs, and must not
 * drop the library's caches the way a real write does.
 */
export async function getFeedPage(cursor: string | null, signal?: AbortSignal, limit = FEED_PAGE_SIZE): Promise<FeedPage> {
  const response = await send('/page', { method: 'POST', body: JSON.stringify({ cursor, limit }), signal })
  const body = await response.json() as Partial<FeedPage>
  return {
    items: Array.isArray(body.items) ? body.items.filter(validItem) : [],
    next_cursor: typeof body.next_cursor === 'string' && body.next_cursor ? body.next_cursor : null,
  }
}

/** Posts one batch. `keepalive` lets the last batch leave with the page. */
export async function postFeedEvents(events: FeedEvent[], keepalive = false): Promise<void> {
  await send('/events', { method: 'POST', body: JSON.stringify({ events }), keepalive })
}

/** A choice needs its own acknowledgement and a bounded wait before Retry. */
export async function saveFeedChoice(impression: string, kind: 'hide' | 'undo_hide' | 'more', hideVersion?: number): Promise<void> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 10_000)
  try {
    await send('/events', {
      method: 'POST', keepalive: true, signal: controller.signal,
      body: JSON.stringify({ events: [{ impression_id: impression, kind, hide_version: hideVersion }] }),
    })
  } finally {
    clearTimeout(timer)
  }
}

export async function getFeedPreferences(): Promise<FeedPreferences> {
  const { data } = await api.get<FeedPreferences>('/api/v1/reels/preferences')
  return { recommend_my_dives: data?.recommend_my_dives !== false }
}

export async function setFeedPreferences(prefs: FeedPreferences): Promise<FeedPreferences> {
  const { data } = await api.put<FeedPreferences>('/api/v1/reels/preferences', prefs)
  return { recommend_my_dives: data?.recommend_my_dives !== false }
}

export async function resetFeedHistory(): Promise<void> {
  await api.delete('/api/v1/reels/history')
}
