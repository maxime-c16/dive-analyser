import React from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { BrowserRouter, MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ForYou, { appendFeedItems, FEED_PREFETCH_REMAINING } from './ForYou'
import type { ClipFeed } from '../components/clip-viewer/ClipViewer'
import type { Attempt } from '../utils/attemptPresentation'
import type { FeedItem } from '../services/reelsFeedApi'

let user: { user_id: number } | null = { user_id: 7 }
vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ user, refresh: async () => {} }),
}))

/** The viewer stand-in: shows the current clip and exposes the feed hooks. */
let viewer: { attempt: Attempt; attempts: Attempt[]; onMove: (a: Attempt) => void; onClose: () => void; feed: ClipFeed; feedTabs?: { onSelect: (tab: 'forYou' | 'mine') => void }; backLabel?: string } | null = null
vi.mock('../components/clip-viewer/ClipViewer', () => ({
  default: (props: NonNullable<typeof viewer>) => {
    viewer = props
    return (
      <div data-testid="clip-viewer">
        <p>clip {props.attempt.id}</p>
        <div role="status">{props.feed.status}</div>
        <button aria-pressed={props.feed.more} onClick={props.feed.onMore}>More like this</button>
        <button onClick={props.feed.onHide}>Hide this dive</button>
      </div>
    )
  },
}))

const imp = (id: number) => id.toString(16).padStart(32, '0')
const item = (id: number): FeedItem => ({ attempt: { id, dive_code: '105B' } as Attempt, impression_id: imp(id) })

type Reply = { status?: number; items?: number[]; next?: string | null }
let pages: Reply[] = []
let requests: Array<{ cursor: string | null }> = []
let events: Array<{ impression_id: string; kind: string }> = []

beforeEach(() => {
  user = { user_id: 7 }
  viewer = null
  pages = []
  requests = []
  events = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body ?? '{}'))
    if (url.endsWith('/reels/page')) {
      requests.push({ cursor: body.cursor })
      const reply = pages.shift() ?? { items: [], next: null }
      if (reply.status) return { ok: false, status: reply.status, json: async () => ({}) }
      return { ok: true, status: 200, json: async () => ({ items: (reply.items ?? []).map(item), next_cursor: reply.next ?? null }) }
    }
    if (url.endsWith('/reels/events')) {
      events.push(...body.events)
      return { ok: true, status: 204 }
    }
    throw new Error(`unexpected ${url}`)
  }))
})
afterEach(() => { vi.unstubAllGlobals() })

function open() {
  return render(
    <MemoryRouter initialEntries={['/dives/for-you']}>
      <Routes>
        <Route path="/dives/for-you" element={<ForYou />} />
        <Route path="/dives" element={<p>Library</p>} />
      </Routes>
    </MemoryRouter>,
  )
}

/** Plays the current clip in the foreground until the given media time. */
function play(to: number, duration = 4) {
  const video = document.createElement('video')
  let time = 0
  Object.defineProperties(video, {
    duration: { get: () => duration },
    currentTime: { get: () => time },
    paused: { get: () => false },
    seeking: { get: () => false },
  })
  act(() => { viewer!.feed.onVideo!(viewer!.attempt.id, video) })
  while (time < to) {
    time = Math.min(to, time + 0.25)
    video.dispatchEvent(new Event('timeupdate'))
  }
}

const flushEvents = () => act(async () => { await vi.advanceTimersByTimeAsync(5_000) })

describe('For You feed', () => {
  it('merges pages without moving or duplicating clips already queued', () => {
    const first = [item(1), item(2)]
    expect(appendFeedItems(first, [item(2), item(3), item(3)]).map(entry => entry.attempt.id)).toEqual([1, 2, 3])
    expect(appendFeedItems(first, [item(1)])).toBe(first)
  })

  it('opens the first page in the viewer and appends the next one near the end', async () => {
    pages = [{ items: [1, 2, 3], next: 'c'.repeat(32) + '.1' }, { items: [3, 4, 5], next: null }]
    open()
    expect(await screen.findByText('clip 1')).toBeInTheDocument()
    // Three clips loaded is within the prefetch distance: the next page comes.
    expect(FEED_PREFETCH_REMAINING).toBeGreaterThanOrEqual(2)
    await waitFor(() => expect(viewer!.attempts.map(a => a.id)).toEqual([1, 2, 3, 4, 5]))
    expect(requests).toEqual([{ cursor: null }, { cursor: 'c'.repeat(32) + '.1' }])
    act(() => viewer!.onMove(viewer!.attempts[4]))
    expect(screen.getByRole('status')).toHaveTextContent('You’re all caught up.')
  })

  it('starts a new visit when the cursor expired and keeps one copy of each clip', async () => {
    pages = [{ items: [1, 2], next: 'd'.repeat(32) + '.1' }, { status: 410 }, { items: [2, 6], next: null }]
    open()
    await waitFor(() => expect(viewer?.attempts.map(a => a.id)).toEqual([1, 2, 6]))
    expect(requests.map(r => r.cursor)).toEqual([null, 'd'.repeat(32) + '.1', null])
  })

  it('reports a view, then a skip when the member moves on before the end', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      pages = [{ items: [1, 2], next: null }]
      open()
      await screen.findByText('clip 1')
      play(1)
      act(() => viewer!.onMove(viewer!.attempts[1]))
      await screen.findByText('clip 2')
      // Clip 2 never started: moving back is neither a view nor a skip.
      act(() => viewer!.onMove(viewer!.attempts[0]))
      await flushEvents()
      expect(events).toEqual([
        { impression_id: imp(1), kind: 'view' },
        { impression_id: imp(1), kind: 'skip' },
      ])
    } finally {
      vi.useRealTimers()
    }
  })

  it('counts a clip watched to the end as complete, not skipped', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      pages = [{ items: [1, 2], next: null }]
      open()
      await screen.findByText('clip 1')
      play(4)
      act(() => viewer!.onMove(viewer!.attempts[1]))
      await flushEvents()
      expect(events.map(e => e.kind)).toEqual(['view', 'complete'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('sends a social action only after the clip was seen', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      pages = [{ items: [1], next: null }]
      open()
      await screen.findByText('clip 1')
      act(() => viewer!.feed.onSocial!(1))
      await flushEvents()
      expect(events).toEqual([])
      play(0.5)
      await flushEvents()
      expect(events.map(e => e.kind)).toEqual(['view', 'social'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('hides a clip at once, moves to the next and never counts it as a skip', async () => {
    pages = [{ items: [1, 2, 3], next: null }]
    open()
    await screen.findByText('clip 1')
    play(1)
    fireEvent.click(screen.getByRole('button', { name: 'Hide this dive' }))
    expect(await screen.findByText('clip 2')).toBeInTheDocument()
    expect(viewer!.attempts.map(a => a.id)).toEqual([2, 3])
    expect(screen.getByRole('status')).toHaveTextContent('Hidden.')
    await waitFor(() => expect(events).toContainEqual({ impression_id: imp(1), kind: 'hide', hide_version: 1 }))
    expect(events.some(e => e.kind === 'skip')).toBe(false)
  })

  it('records "more like this" once and shows it as chosen', async () => {
    pages = [{ items: [1], next: null }]
    open()
    await screen.findByText('clip 1')
    const button = screen.getByRole('button', { name: 'More like this' })
    fireEvent.click(button)
    fireEvent.click(button)
    await waitFor(() => expect(button).toHaveAttribute('aria-pressed', 'true'))
    await waitFor(() => expect(events).toEqual([{ impression_id: imp(1), kind: 'more' }]))
  })

  it('says when there is nothing to show yet', async () => {
    pages = [{ items: [], next: null }]
    open()
    expect(await screen.findByRole('heading', { name: 'Nothing to show yet' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Back to Library' })).toHaveAttribute('href', '/dives')
  })

  it('keeps loading through short pages that found nothing yet', async () => {
    pages = [{ items: [], next: 'e'.repeat(32) + '.1' }, { items: [], next: 'e'.repeat(32) + '.2' }, { items: [9], next: null }]
    open()
    expect(await screen.findByText('clip 9')).toBeInTheDocument()
    expect(requests.map(r => r.cursor)).toEqual([null, 'e'.repeat(32) + '.1', 'e'.repeat(32) + '.2'])
    expect(screen.queryByRole('heading', { name: 'Nothing to show yet' })).not.toBeInTheDocument()
  })

  it('offers a retry after a failed first page', async () => {
    pages = [{ status: 500 }, { items: [4], next: null }]
    open()
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('clip 4')).toBeInTheDocument()
  })

  it('explains when the session has no access to the feed', async () => {
    pages = [{ status: 403 }]
    open()
    expect(await screen.findByRole('heading', { name: 'For You isn’t available for this session.' })).toBeInTheDocument()
  })

  it('starts over for another account', async () => {
    pages = [{ items: [1], next: null }, { items: [9], next: null }]
    const view = open()
    await screen.findByText('clip 1')
    user = { user_id: 8 }
    view.rerender(
      <MemoryRouter initialEntries={['/dives/for-you']}>
        <Routes><Route path="/dives/for-you" element={<ForYou />} /></Routes>
      </MemoryRouter>,
    )
    expect(await screen.findByText('clip 9')).toBeInTheDocument()
    expect(viewer!.attempts.map(a => a.id)).toEqual([9])
  })

  it('returns to the library on close', async () => {
    pages = [{ items: [1], next: null }]
    open()
    await screen.findByText('clip 1')
    expect(viewer!.backLabel).toBeUndefined()
    act(() => viewer!.onClose())
    expect(await screen.findByText('Library')).toBeInTheDocument()
  })

  it('opened from another page without a return address, closes back to that page', async () => {
    pages = [{ items: [1], next: null }]
    window.history.replaceState({ usr: null, key: 'start', idx: 0 }, '', '/getting-started')
    window.history.pushState({ usr: null, key: 'feed', idx: 1 }, '', '/dives/for-you')
    render(
      <BrowserRouter>
        <Routes>
          <Route path="/dives/for-you" element={<ForYou />} />
          <Route path="/getting-started" element={<p>Getting started</p>} />
          <Route path="/dives" element={<p>Library</p>} />
        </Routes>
      </BrowserRouter>,
    )
    await screen.findByText('clip 1')
    expect(viewer!.backLabel).toBe('Back')
    act(() => viewer!.onClose())
    expect(await screen.findByText('Getting started')).toBeInTheDocument()
    window.history.replaceState(null, '', '/')
  })
})

it('sends a fast swipe before requesting the next ranking', async () => {
  pages = [{ items: [1, 2, 3, 4], next: 'a'.repeat(32) + '.1' }, { items: [7] }]
  open()
  await screen.findByText('clip 1')
  play(0.5)
  act(() => viewer!.onMove(viewer!.attempts[1]))
  await waitFor(() => expect(viewer!.attempts).toHaveLength(5))
  const endpoints = vi.mocked(fetch).mock.calls.map(([url]) => String(url).split('/').pop())
  expect(endpoints).toEqual(['page', 'events', 'page'])
  expect(events.map(event => event.kind)).toEqual(['view', 'skip'])
})

it('keeps loading pages if the feedback request stalls', async () => {
  pages = [{ items: [1, 2, 3, 4], next: 'a'.repeat(32) + '.1' }, { items: [7] }]
  open()
  await screen.findByText('clip 1')
  play(0.5)
  vi.mocked(fetch).mockImplementationOnce(() => new Promise<Response>(() => {}))
  act(() => viewer!.onMove(viewer!.attempts[1]))
  await waitFor(() => expect(viewer!.attempts).toHaveLength(5))
})

it('leaves a swipe after the water entry neutral and flushes on visible pagehide', async () => {
  pages = [{ items: [1, 2] }]
  open()
  await screen.findByText('clip 1')
  play(4, 5)
  act(() => viewer!.onMove(viewer!.attempts[1]))
  expect(document.visibilityState).toBe('visible')
  act(() => window.dispatchEvent(new Event('pagehide')))
  await waitFor(() => expect(events.map(e => e.kind)).toEqual(['view']))
  expect(vi.mocked(fetch).mock.calls.slice(-1)[0]?.[1]?.keepalive).toBe(true)
})

it('uses short pages so an explicit preference can affect the next ranking within a few swipes', async () => {
  pages = [{ items: [1, 2, 3, 4, 5], next: 'a'.repeat(32) + '.1' }, { items: [6] }]
  open()
  await screen.findByText('clip 1')
  expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body)).limit).toBe(5)
  fireEvent.click(screen.getByText('More like this'))
  await screen.findByText('You’ll see more like this.')
  act(() => viewer!.onMove(viewer!.attempts[2]))
  await waitFor(() => expect(requests).toHaveLength(2))
  expect(vi.mocked(fetch).mock.calls.map(([url]) => String(url).split('/').pop())).toEqual(['page', 'events', 'page'])
})

it('waits for a hide acknowledgement, retries failure, and undoes even the last hide', async () => {
  pages = [{ items: [1] }]
  open()
  await screen.findByText('clip 1')
  vi.mocked(fetch).mockRejectedValueOnce(new Error('offline'))
  fireEvent.click(screen.getByText('Hide this dive'))
  expect(screen.getByRole('status')).toHaveTextContent('Saving')
  fireEvent.click(await screen.findByText('Retry'))
  const undo = await screen.findByRole('button', { name: 'Undo hide' })
  expect(undo).toHaveFocus()
  fireEvent.click(undo)
  await screen.findByText('clip 1')
  expect(events.map(e => e.kind)).toEqual(['hide', 'undo_hide'])
})

it('keeps new hides separate from stale playback after a cursor renewal', async () => {
  pages = [{ items: [1, 2], next: 'd'.repeat(32) + '.1' }, { status: 410 }, { items: [6, 7] }]
  open()
  await waitFor(() => expect(viewer?.attempts.map(a => a.id)).toEqual([1, 2, 6, 7]))
  play(0.5)
  act(() => viewer!.onMove(viewer!.attempts[2]))
  fireEvent.click(screen.getByText('Hide this dive'))
  await screen.findByText('Undo hide')
  expect(events).toEqual([{ impression_id: imp(6), kind: 'hide', hide_version: 1 }])
  expect(viewer!.attempts.map(a => a.id)).toEqual([1, 2, 7])
})

it('keeps Undo available after a later confirmation times out', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    pages = [{ items: [1, 2] }]
    open()
    await screen.findByText('clip 1')
    fireEvent.click(screen.getByText('Hide this dive'))
    await screen.findByText('Undo hide')
    fireEvent.click(screen.getByText('More like this'))
    await screen.findByText('You’ll see more like this.')
    await act(async () => { await vi.advanceTimersByTimeAsync(7_000) })
    expect(screen.getByRole('button', { name: 'Undo hide' })).toBeVisible()
  } finally {
    vi.useRealTimers()
  }
})

it('keeps paging Retry accessible alongside Undo', async () => {
  pages = [{ items: [1, 2, 3, 4], next: 'a'.repeat(32) + '.1' }, { status: 500 }, { items: [5] }]
  open()
  await screen.findByText('clip 1')
  fireEvent.click(screen.getByText('Hide this dive'))
  await screen.findByRole('button', { name: 'Undo hide' })
  act(() => viewer!.onMove(viewer!.attempts[2]))
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(viewer!.attempts.map(item => item.id)).toEqual([2, 3, 4, 5]))
  expect(screen.getByRole('button', { name: 'Undo hide' })).toBeVisible()
})

it('pauses a long run of empty pages and resumes from the saved cursor', async () => {
  const prefix = 'e'.repeat(32)
  pages = [{ next: prefix + '.1' }, { next: prefix + '.2' }, { next: prefix + '.3' }, { items: [7] }]
  open()
  const resume = await screen.findByRole('button', { name: 'Continue searching' })
  expect(requests.map(request => request.cursor)).toEqual([null, prefix + '.1', prefix + '.2'])
  expect(screen.queryByText('Nothing to show yet')).not.toBeInTheDocument()
  fireEvent.click(resume)
  expect(await screen.findByText('clip 7')).toBeInTheDocument()
  expect(requests[3].cursor).toBe(prefix + '.3')
})


describe('the "My dives" tab', () => {
  it('a For You restored by the mobile tab bar hands "My dives" no way back into the previous tab', async () => {
    localStorage.setItem('player-tab-mine-clip', '42')
    pages = [{ items: [1], next: null }]
    let state: unknown
    function Where() {
      state = useLocation().state
      return <p>Library</p>
    }
    render(
      <MemoryRouter initialEntries={[{ pathname: '/dives/for-you', state: { mobileTabRestore: 0 } }]}>
        <Routes>
          <Route path="/dives/for-you" element={<ForYou />} />
          <Route path="/dives" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByText('clip 1')
    await act(async () => { viewer!.feedTabs!.onSelect('mine') })
    await waitFor(() => expect(state).toMatchObject({ playerTabs: true, playerDepth: 2, playerNoOrigin: true }))
    expect(state).not.toHaveProperty('mobileTabRestore')
    localStorage.removeItem('player-tab-mine-clip')
  })

  it('opens the newest own dive, and coming back resumes the same feed at the same clip', async () => {
    localStorage.removeItem('player-tab-mine-clip')
    pages = [{ items: [1, 2, 3], next: 'c'.repeat(32) + '.1' }]
    const { api } = await import('../services/api')
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: { items: [{ id: 42 }] } } as never)
    let where = ''
    let depth: unknown
    function Where() {
      const location = useLocation()
      where = location.pathname + location.search
      depth = (location.state as { playerDepth?: unknown } | null)?.playerDepth
      return <p>Library</p>
    }
    const { unmount } = render(
      <MemoryRouter initialEntries={['/dives/for-you']}>
        <Routes>
          <Route path="/dives/for-you" element={<ForYou />} />
          <Route path="/dives" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByText('clip 1')
    act(() => viewer!.onMove({ id: 2 } as Attempt))
    await act(async () => { viewer!.feedTabs!.onSelect('mine') })
    await waitFor(() => expect(where).toBe('/dives?scope=self&clip=42'))
    expect(localStorage.getItem('player-tab')).toBe('mine')
    // "My dives" sits one history entry above For You: closing it skips both feeds.
    expect(depth).toBe(2)
    unmount()

    const before = requests.length
    render(
      <MemoryRouter initialEntries={[{ pathname: '/dives/for-you', state: { tab: 'forYou' } }]}>
        <Routes><Route path="/dives/for-you" element={<ForYou />} /></Routes>
      </MemoryRouter>,
    )
    expect(await screen.findByText('clip 2')).toBeInTheDocument()
    expect(requests.length).toBe(before)  // same visit, nothing fetched again
    get.mockRestore()
  })

  it('a slow library swaps the video for the player shell, and "For You" again cancels the switch', async () => {
    localStorage.removeItem('player-tab-mine-clip')
    pages = [{ items: [1, 2], next: null }]
    const { api } = await import('../services/api')
    let answer: (value: unknown) => void = () => {}
    const get = vi.spyOn(api, 'get').mockReturnValue(new Promise(resolve => { answer = resolve }) as never)
    let where = ''
    function Where() {
      where = useLocation().pathname
      return <p>Library</p>
    }
    render(
      <MemoryRouter initialEntries={['/dives/for-you']}>
        <Routes>
          <Route path="/dives/for-you" element={<ForYou />} />
          <Route path="/dives" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByText('clip 1')
    act(() => { viewer!.feedTabs!.onSelect('mine') })
    const tabs = await screen.findByRole('navigation')
    expect(screen.queryByText('clip 1')).not.toBeInTheDocument()
    expect(tabs.querySelector('[aria-current="page"]')).toHaveAttribute('data-tab', 'mine')
    fireEvent.click(tabs.querySelector('[data-tab="forYou"]')!)
    expect(await screen.findByText('clip 1')).toBeInTheDocument()
    await act(async () => { answer({ data: { items: [{ id: 42 }] } }) })
    expect(where).toBe('')
    expect(localStorage.getItem('player-tab')).toBe('forYou')
    get.mockRestore()
  })

  it('closing the player during a pending switch cancels it', async () => {
    localStorage.removeItem('player-tab-mine-clip')
    pages = [{ items: [1, 2], next: null }]
    const { api } = await import('../services/api')
    let answer: (value: unknown) => void = () => {}
    const get = vi.spyOn(api, 'get').mockReturnValue(new Promise(resolve => { answer = resolve }) as never)
    const visits: string[] = []
    function Where() {
      const location = useLocation()
      visits.push(location.pathname + location.search)
      return <p>Library</p>
    }
    render(
      <MemoryRouter initialEntries={['/dives/for-you']}>
        <Routes>
          <Route path="/dives/for-you" element={<ForYou />} />
          <Route path="/dives" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    )
    await screen.findByText('clip 1')
    act(() => { viewer!.feedTabs!.onSelect('mine') })
    act(() => { viewer!.onClose() })
    await screen.findByText('Library')
    await act(async () => { answer({ data: { items: [{ id: 42 }] } }) })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 300)) })
    expect(visits.every(path => !path.includes('clip='))).toBe(true)
    get.mockRestore()
  })
})
