import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { MediaStatus } from '../services/mediaApi'

const statuses = new Map<string, MediaStatus>()
vi.mock('../services/mediaApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/mediaApi')>()),
  getMediaStatus: vi.fn(async (uuid: string) => {
    const status = statuses.get(uuid)
    if (!status) throw new Error('missing')
    return status
  }),
}))

import { LOCAL_HQ_MBPS, localCopyPending, localObjectUrl, localPlaybackKey, planClip, resetLocalClips, wantLocalClips } from './reelsMedia'
import { mediaSourceOf, playsLocalCopy, setMediaSource, clearMediaSource } from './hlsPlayback'
import { recordThroughput, resetPlaybackPolicy, setQualityPreference } from './playbackPolicy'

const derivative = (id: number) => ({ state: 'ready', playback_url: `/api/v1/media/revisions/${id}/play`, revision_id: id, aliased_to: null, hls_url: null })
const missing = { state: 'missing', playback_url: null, revision_id: null, aliased_to: null, hls_url: null }

function durable(uuid: string): MediaStatus {
  return {
    video_uuid: uuid, status: 'ready', playback_url: '/api/v1/media/revisions/1/play',
    derivatives: { light: derivative(2), hq: derivative(3), poster: missing },
    cache_entries: [],
  } as unknown as MediaStatus
}
function original(uuid: string, id: number): MediaStatus {
  return {
    video_uuid: uuid, status: 'ready', playback_url: `/api/v1/media/revisions/${id}/play`, full_quality_url: `/api/v1/media/revisions/${id}/play`,
    derivatives: { light: missing, hq: missing, poster: missing }, cache_entries: [],
  } as unknown as MediaStatus
}
function proxy(uuid: string): MediaStatus {
  return {
    video_uuid: uuid, status: 'ready', playback_url: `/api/v1/media/cache/9/play?v=abc`,
    derivatives: { light: missing, hq: missing, poster: missing },
    cache_entries: [{ id: 9, rendition: 'proxy_720p', status: 'ready', playback_url: '/api/v1/media/cache/9/play?v=abc' }],
  } as unknown as MediaStatus
}

let refuseRemote = false
let answerJson = false
const fetched: string[] = []
beforeEach(() => {
  resetPlaybackPolicy()
  statuses.clear()
  fetched.length = 0
  refuseRemote = false
  answerJson = false
  let next = 0
  vi.stubGlobal('URL', Object.assign(URL, {
    createObjectURL: vi.fn(() => `blob:test/${next++}`),
    revokeObjectURL: vi.fn(),
  }))
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    fetched.push(url)
    // Storage without CORS: the browser refuses the read before any byte.
    if (refuseRemote && !url.startsWith('/api/v1/media/cache/')) throw new TypeError('Load failed')
    if (answerJson) return new Response('{"liked":false}', { status: 200, headers: { 'Content-Type': 'application/json' } })
    return new Response(new Uint8Array(1000), { status: 200, headers: { 'Content-Type': 'video/mp4', 'Content-Length': '1000', ETag: '"x"' } })
  }))
})
afterEach(() => {
  resetLocalClips()
  vi.unstubAllGlobals()
})

const settle = () => new Promise(resolve => setTimeout(resolve, 20))

it('keeps Light on the phone until the link has room for HQ, and follows a pinned quality', () => {
  expect(planClip('a', durable('a'))).toBe('/api/v1/media/revisions/2/play')
  recordThroughput(LOCAL_HQ_MBPS + 1)
  expect(planClip('a', durable('a'))).toBe('/api/v1/media/revisions/3/play')
  setQualityPreference('light')
  expect(planClip('a', durable('a'))).toBe('/api/v1/media/revisions/2/play')
  setQualityPreference('original')
  expect(planClip('a', durable('a'))).toBeNull()
  setQualityPreference('auto')
  // Without durable renditions, the file the player starts on.
  expect(planClip('b', original('b', 7))).toBe('/api/v1/media/revisions/7/play')
  expect(planClip('c', proxy('c'))).toBe('/api/v1/media/cache/9/play?v=abc')
})

it('downloads the clips around the viewer next-first, and plays them from memory under their remote URL', async () => {
  statuses.set('next', original('next', 7))
  statuses.set('prev', proxy('prev'))
  wantLocalClips(['next', 'prev'])
  await vi.waitFor(() => expect(localPlaybackKey('prev')).toBe('/api/v1/media/cache/9/play?v=abc'))
  expect(fetched[0]).toBe('/api/v1/media/revisions/7/play')
  expect(localPlaybackKey('next')).toBe('/api/v1/media/revisions/7/play')

  const video = document.createElement('video')
  setMediaSource(video, '/api/v1/media/revisions/7/play')
  expect(video.getAttribute('src')).toMatch(/^blob:test\//)
  expect(mediaSourceOf(video)).toBe('/api/v1/media/revisions/7/play')
  expect(playsLocalCopy(video)).toBe(true)
  // A clip without a local copy streams as before.
  setMediaSource(video, '/api/v1/media/revisions/99/play')
  expect(video.getAttribute('src')).toBe('/api/v1/media/revisions/99/play')
  expect(playsLocalCopy(video)).toBe(false)
})

it('waits for a storage copy only once storage has let the page read one', async () => {
  // The first storage copy may be refused after its grant: the player streams.
  let release: () => void = () => {}
  const slow = new Promise<void>(resolve => { release = resolve })
  const realFetch = globalThis.fetch
  let asked = false
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith('/7/play')) {
      asked = true
      await slow
    }
    return realFetch(input, init)
  }))
  statuses.set('first', original('first', 7))
  wantLocalClips(['first'])
  await vi.waitFor(() => expect(asked).toBe(true))
  await settle()
  expect(localCopyPending('first')).toBe(false)
  release()
  await vi.waitFor(() => expect(localPlaybackKey('first')).not.toBeNull())
  // Storage proved readable: the next copy in flight is worth waiting for.
  statuses.set('second', original('second', 8))
  wantLocalClips(['first', 'second'])
  await vi.waitFor(() => expect(localCopyPending('second') || localPlaybackKey('second') !== null).toBe(true))
})

it('never frees a copy an element still plays', async () => {
  statuses.set('a', proxy('a'))
  wantLocalClips(['a'])
  await vi.waitFor(() => expect(localPlaybackKey('a')).not.toBeNull())
  const objectUrl = localObjectUrl(localPlaybackKey('a')!)!
  const video = document.createElement('video')
  setMediaSource(video, localPlaybackKey('a')!)
  resetLocalClips()
  expect(URL.revokeObjectURL).not.toHaveBeenCalledWith(objectUrl)
  clearMediaSource(video)
  expect(URL.revokeObjectURL).toHaveBeenCalledWith(objectUrl)
})

it('streams storage clips when storage refuses script reads, and keeps same-origin files local', async () => {
  refuseRemote = true
  statuses.set('remote', original('remote', 7))
  statuses.set('local', proxy('local'))
  wantLocalClips(['remote', 'local'])
  await vi.waitFor(() => expect(localPlaybackKey('local')).not.toBeNull(), { timeout: 3000 })
  await vi.waitFor(() => expect(localCopyPending('remote')).toBe(false), { timeout: 3000 })
  // Refused twice without a byte: storage is closed to script reads.
  await vi.waitFor(() => expect(fetched.filter(url => url === '/api/v1/media/revisions/7/play')).toHaveLength(2), { timeout: 3000 })
  await settle()
  expect(localPlaybackKey('remote')).toBeNull()
  // The next window does not try storage again for a while.
  fetched.length = 0
  statuses.set('other', original('other', 8))
  wantLocalClips(['other'])
  await settle()
  expect(fetched).not.toContain('/api/v1/media/revisions/8/play')
  expect(localCopyPending('other')).toBe(false)
})

it('never keeps a page or JSON answer as a clip: that clip streams', async () => {
  answerJson = true
  statuses.set('json', durable('json'))
  wantLocalClips(['json'])
  await vi.waitFor(() => expect(fetched.length).toBeGreaterThan(0), { timeout: 3000 })
  await vi.waitFor(() => expect(localCopyPending('json')).toBe(false), { timeout: 3000 })
  expect(localPlaybackKey('json')).toBeNull()
})

it('a weak link banks Lite, the smallest file, when the clip has one', () => {
  recordThroughput(1)
  const withLite = durable('m')
  withLite.derivatives!.lite = derivative(4)
  expect(planClip('m', withLite)).toBe('/api/v1/media/revisions/4/play')
  // No Lite yet (older package): Light, as before.
  expect(planClip('n', durable('n'))).toBe('/api/v1/media/revisions/2/play')
})

it('banks twice as many clips ahead on a weak link (tunnels), the next one first', async () => {
  const { localClipOrder, LOCAL_CLIPS_AHEAD, LOCAL_CLIPS_AHEAD_WEAK } = await import('./reelsMedia')
  const feed = Array.from({ length: 60 }, (_, i) => i)
  recordThroughput(40)
  expect(localClipOrder(feed, 10)).toHaveLength(LOCAL_CLIPS_AHEAD + 2) // + this one and the previous one
  expect(localClipOrder(feed, 10).slice(0, 4)).toEqual([11, 10, 12, 9])
  resetPlaybackPolicy()
  recordThroughput(1)
  expect(localClipOrder(feed, 10)).toHaveLength(LOCAL_CLIPS_AHEAD_WEAK + 2)
})

it('a copy whose first attempt failed before any byte is not worth waiting for', async () => {
  let calls = 0
  vi.stubGlobal('fetch', vi.fn(async () => {
    calls += 1
    return new Response('busy', { status: 503 })
  }))
  statuses.set('flaky', durable('flaky'))
  wantLocalClips(['flaky'])
  await vi.waitFor(() => expect(calls).toBeGreaterThan(0), { timeout: 3000 })
  await vi.waitFor(() => expect(localCopyPending('flaky')).toBe(false), { timeout: 3000 })
})
