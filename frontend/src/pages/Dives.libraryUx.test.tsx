/**
 * Library UX regression tests for the discovery-report fixes (scope A):
 * - cross-rubrique workspacememory respecting explicit URLs and identities;
 * - figure-name search across the whole authorized scope (client mirrors API);
 * - period filter (`period` URL param → `date_from`);
 * - sequential pagination (one control at a time, truthful remaining count);
 * - a code-card score chip resolves an attempt beyond the loaded page.
 */
import React from 'react'
import { BrowserRouter } from 'react-router-dom'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'
import Dives from './Dives'
import { nameSearchCodes } from '../utils/diveNameSearch'
import { clearLibraryCache } from '../services/libraryCache'

// Cold lazy-route imports transformed by Vitest can take well over 5s on the
// shared 2-CPU server while the gate runs next to production: every test
// that opens a lazy route below waits with this shared budget instead of the
// 1s default.
const LAZY_ROUTE_WAIT = 20_000

let mockUser: Record<string, unknown> | null = {
  user_id: 1, role: 'owner', is_admin: true, divers: [{ diver_id: 1, access_kind: 'OWNER' }],
}
vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ user: mockUser }),
}))
vi.mock('../services/api', () => ({ api: { get: vi.fn() } }))
vi.mock('../services/mediaApi', () => ({ getMediaStatus: vi.fn().mockResolvedValue({ poster_url: null, playback_url: null }) }))
vi.mock('../components/DiveVideoPlayer', () => ({ default: ({ videoUuid }: { videoUuid: string }) => <div>Native player {videoUuid}</div> }))

import { api } from '../services/api'
import { getMediaStatus } from '../services/mediaApi'

type LibraryCall = [string, { params?: Record<string, string> }]

const dive = (id: number, code: string, diverId: number, options: Partial<Record<string, unknown>> = {}) => ({
  id, dive_code: code, diver_id: diverId, performance: 'G', performance_numeric: 3, height: '1m',
  dive_datetime: options.dive_datetime as string ?? new Date(Date.UTC(2026, 6, 1, 10, 0, 0, 0) - id * 61_000).toISOString(),
  session_id: 1, is_lineup: false, is_sync: false, platform_type: 'springboard', position: code.slice(-1),
  official_dd: 1.5, phase1_performance: 'G', phase2_performance: 'G', raw_caption: null, video_uuid: `uuid-${id}`, ...options,
})

const divers = [{ id: 1, display_name: 'Maxime', is_primary_user: true }]

const codeSummary = (code: string, latestId: number, ids: number[]) => ({
  dive_code: code, analytics: true, attempt_count: 99, scored_count: 99, session_count: 1,
  average: 7, median: 7, best: 7, success_rate: 100,
  first_attempt_at: '2026-07-01T10:00:00', last_attempt_at: '2026-07-05T10:00:00',
  heights: ['1m'], ratings: { G: 99 }, trend: null, spark: [7, 7], months: {},
  latest: { id: latestId, dive_code: code, dive_datetime: '2026-07-05T10:00:00', video_uuid: `uuid-${latestId}` },
  recent: ids.map(id => ({ id, performance: 'G', score: 7, dive_datetime: `2026-07-0${id}T10:00:00`, height: '1m' })),
})

function renderAt(url: string) {
  window.history.replaceState(null, '', url)
  return render(<BrowserRouter><Dives /></BrowserRouter>)
}

/** Seeds the per-account workspace memory directly (same key as the hook). */
const saveWorkspace = (params: string, scrollY: number, resume?: { anchor: number | null; pages: number }) => {
  const key = `dive-library-view:v1:${JSON.stringify([mockUser!.user_id, mockUser!.role, mockUser!.is_admin, ['1:OWNER']])}`
  sessionStorage.setItem(key, JSON.stringify({ p: params, y: scrollY, ...(resume ? { d: resume } : {}) }))
}

beforeEach(() => {
  mockUser = { user_id: 1, role: 'owner', is_admin: true, divers: [{ diver_id: 1, access_kind: 'OWNER' }] }
  sessionStorage.clear()
  vi.mocked(getMediaStatus).mockResolvedValue({ poster_url: null, playback_url: null } as any)
  vi.mocked(api.get).mockImplementation((url: string) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    return Promise.resolve({ data: { items: [dive(1, '103B', 1), dive(2, '201C', 1), dive(3, '103B', 1, { raw_caption: 'back dive practice' })], next_cursor: null } })
  })
})

// ---- Figure-name search: catalog-derived candidates ----

it('derives exact candidate codes from figure words in both languages', () => {
  const backDive = nameSearchCodes('BACK DIVE')
  expect(backDive.status).toBe('match')
  expect(backDive.codes.length).toBeLessThanOrEqual(1024)
  expect(backDive.codes).toContain('201C')
  expect(backDive.codes).not.toContain('303C')

  // French wording resolves without accents and matches the same families.
  const arriere = nameSearchCodes('arrière')
  expect(arriere.status).toBe('match')
  expect(arriere.codes).toContain('203C')
  expect(arriere.codes).not.toContain('303C')

  // Longer figure wording narrows further (position C only).
  const backDiveTuck = nameSearchCodes('BACK DIVE TUCK')
  expect(backDiveTuck.codes).toContain('201C')
  expect(backDiveTuck.codes).not.toContain('201B')

  expect(nameSearchCodes('smack')).toEqual({ status: 'unused', codes: [] })
  // A rotation-family word alone is too broad for a bounded code list.
  expect(nameSearchCodes('somersaults')).toEqual({ status: 'unsupported', codes: [] })
})

it('sends the derived codes to the API and keeps caption matches alongside them', async () => {
  renderAt('/dives')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  const search = screen.getByRole('textbox', { name: 'Search dives' })
  // Deferred rendering (useDeferredValue) lands late on busy runners; the
  // call itself is what is being asserted, so keep a generous window.
  await userEvent.type(search, 'back dive')
  // Read the live call list INSIDE the poll: a snapshot taken before the
  // wait cannot see the calls the deferred render (`useDeferredValue`)
  // fires still later — that stale-array form is what timed out in CI.
  // The causal assertion (the API receives the derived behaviour codes)
  // stays unchanged; 3 s of real-time polling only re-reads fresh calls.
  await waitFor(() => {
    const libraryCalls = vi.mocked(api.get).mock.calls.filter(([url]) => url === '/api/v1/dives/library')
    expect(libraryCalls.some(([, config]) => (config as { params: Record<string, string> }).params?.code_filter !== undefined)).toBe(true)
  }, { timeout: 3000 })
  // The client filter mirrors the API's OR-composition: the caption-less
  // named dive stays visible too; the plain caption-less 103B drops out.
  await waitFor(() => expect(screen.queryByRole('button', { name: /Open 201C attempt/ })).not.toBeNull())
  expect(screen.queryAllByRole('button', { name: /Open 103B attempt/ })).toHaveLength(1)
})

it('falls back to phrase search when no figure word is present', async () => {
  renderAt('/dives')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  await userEvent.type(screen.getByRole('textbox', { name: 'Search dives' }), 'smack')
  await waitFor(() => {
    const nextCalls = vi.mocked(api.get).mock.calls.filter(([url]) => url === '/api/v1/dives/library')
    const last = nextCalls[nextCalls.length - 1] as unknown as [string, { params: Record<string, string> }]
    expect(last[1].params?.search_text).toBe('SMACK')
    expect(last[1].params?.code_filter).toBeUndefined()
  })
})

// ---- Period filter ----

it('turns the period preset into a bounded date_from', async () => {
  renderAt('/dives')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Period' }), 'Past 3 months')
  await waitFor(() => expect(window.location.search).toBe('?period=90d'))
  const calls = vi.mocked(api.get).mock.calls.filter(([url]) => url === '/api/v1/dives/library') as unknown as LibraryCall[]
  expect(calls[calls.length - 1][1].params?.date_from).toMatch(/^\d{4}-\d{2}-\d{2}T00:00:00$/)
  await userEvent.click(screen.getByRole('button', { name: /Reset filters/ }))
  expect(window.location.search).not.toContain('period')
})

// ---- Cross-rubrique workspace memory ----

// ---- Cross-rubrique workspace memory ----

it('restores filters, view and period when returning to a bare Library URL', async () => {
  vi.mocked(api.get).mockImplementation((url: string) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    // The period is honored by the API in production (date_from) and screened
    // again by the client; give the fixture rows that stay inside it.
    return Promise.resolve({ data: {
      items: [
        dive(1, '103B', 1, { dive_datetime: new Date(Date.now() - 86_400_000).toISOString() }),
        dive(3, '103B', 1, { dive_datetime: new Date(Date.now() - 86_400_000).toISOString(), raw_caption: 'practice notes' }),
      ],
      next_cursor: null,
    } })
  })
  const view = renderAt('/dives?scope=all&q=103B&view=list&period=30d')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  view.unmount()

  renderAt('/dives')
  expect(await screen.findByRole('textbox', { name: 'Search dives' })).toHaveValue('103B')
  expect(screen.getByRole('button', { name: 'List view' })).toHaveAttribute('aria-pressed', 'true')
  const restored = new URLSearchParams(window.location.search)
  expect(restored.get('q')).toBe('103B')
  expect(restored.get('scope')).toBe('all')
  expect(restored.get('view')).toBe('list')
  expect(restored.get('period')).toBe('30d')
  const calls = vi.mocked(api.get).mock.calls.filter(([url]) => url === '/api/v1/dives/library') as unknown as LibraryCall[]
  expect(calls[0][1].params?.code_prefix).toBe('103B')
  expect(calls[0][1].params?.date_from).toMatch(/^\d{4}-\d{2}-\d{2}T00:00:00$/)
})

it('never restores over an explicit Library URL or a clip deep link', async () => {
  const view = renderAt('/dives?scope=all&q=103B&view=list')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  view.unmount()

  renderAt('/dives?scope=all')
  expect(await screen.findByRole('textbox', { name: 'Search dives' })).toHaveValue('')
  expect(await screen.findAllByRole('button', { name: /Open .* attempt/ })).toHaveLength(3)
  expect(window.location.search).toBe('?scope=all')

  const clipEntry = renderAt('/dives?clip=2')
  // The clip stage lazy-loads (see LAZY_ROUTE_WAIT): under CI load its
  // settle can outlive the default 1 s wait — wait for the dialog with the
  // same shared budget.
  expect(await screen.findByRole('dialog', {}, { timeout: LAZY_ROUTE_WAIT })).toBeInTheDocument()
  expect((clipEntry.container.querySelector('input[data-dives-search]') as HTMLInputElement).value).toBe('')
  clipEntry.unmount()
})

it('keeps the remembered workspace private to each account', async () => {
  const view = renderAt('/dives?scope=all&q=103B&view=list')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  view.unmount()

  const otherAccount = { user_id: 9, role: 'owner', is_admin: false, divers: [{ diver_id: 7, access_kind: 'OWNER' }] }
  mockUser = otherAccount
  renderAt('/dives')
  expect(await screen.findByRole('textbox', { name: 'Search dives' })).toHaveValue('')
  expect(screen.getByRole('button', { name: 'List view' })).toHaveAttribute('aria-pressed', 'false')
  expect(window.location.search).toBe('')
})

it('restores scroll depth clamped to the page content', async () => {
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 4000 })
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})

  saveWorkspace('scope=all', 6000)
  renderAt('/dives')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  await waitFor(() => expect(scrollSpy).toHaveBeenCalled())
  expect(scrollSpy.mock.calls[0][1]).toBe(4000 - (Number.isFinite(window.innerHeight) ? window.innerHeight : 0) || 0)
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('consumes the restored scroll anchor only on the restored page’s own rows', async () => {
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 4000 })
  const events: string[] = []
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: Record<string, string> }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    events.push('library')
    return Promise.resolve({ data: { items: [dive(1, '103B', 1), dive(2, '201C', 1)], next_cursor: null } })
  })
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => { events.push('scroll') })

  saveWorkspace('scope=all', 6000)
  renderAt('/dives')
  // The restored page (scope=all) must exist BEFORE the anchor is consumed:
  // scrolling it against the stale bare-key cache (or nothing) would break
  // the restoration entirely.
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  await waitFor(() => expect(events).toContain('scroll'))
  const firstScroll = events.indexOf('scroll')
  expect(events.indexOf('library')).toBeGreaterThanOrEqual(0)
  expect(firstScroll).toBeGreaterThan(events.indexOf('library'))
  expect(scrollSpy.mock.calls[0][1]).toBeLessThan(6000)
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('reaches for the Library again after a presentation-only workspace restore', async () => {
  clearLibraryCache()
  saveWorkspace('view=list', 0)
  // No matching cache: a view/sort-only restore leaves the query keys
  // unchanged, so the load effect had stopped watching for the restored
  // URL — the page must still end up loaded, not spinning forever.
  renderAt('/dives')
  expect(await screen.findAllByRole('button', { name: /Open .* attempt/ }, { timeout: 5000 })).toHaveLength(3)
  expect(new URLSearchParams(window.location.search).get('view')).toBe('list')
  expect(screen.getByRole('button', { name: 'List view' })).toHaveAttribute('aria-pressed', 'true')
})

it('screens out-of-period rows from the list while the period page loads', async () => {
  renderAt('/dives')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  // Selecting a period re-queries the API without a matching cache snapshot:
  // the old-period rows stay mounted (deliberate keep-mounted refresh), but
  // they must stop being visible — the client filter mirrors date_from.
  await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Period' }), 'Past 3 months')
  await waitFor(() => expect(window.location.search).toBe('?period=90d'))
  await waitFor(() =>
    expect(screen.queryByRole('button', { name: /Open .* attempt/ })).not.toBeInTheDocument(),
  )
  expect(screen.queryByText(/Something went wrong|could not/)).toBeNull()
})

it('keeps a period deep link from opening an attempt the period excludes', async () => {
  vi.mocked(api.get).mockImplementation((url: string) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    if (url === '/api/v1/dives/3') return Promise.resolve({ data: dive(3, '103B', 1) })
    return Promise.resolve({ data: { items: [], next_cursor: null } })
  })
  // dive(3) carries a July date, outside the 90-day window: the direct-link
  // resolver may resolve it, but the period-bound list must never show —
  // much less open — it.
  renderAt('/dives?period=90d&clip=3')
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  await waitFor(() => expect(window.location.search).toBe('?period=90d'))
})

// ---- Sequential pagination ----

it('never stacks the two pagination controls and reports truthful remaining counts', async () => {
  const page = (from: number) => Array.from({ length: 60 }, (_, i) => dive(from + i, '103B', 1))
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    return Promise.resolve({ data: config?.params?.cursor
      ? { items: page(61), next_cursor: null }
      : { items: page(1), next_cursor: 'next-page' } })
  })
  renderAt('/dives')
  await screen.findAllByRole('button', { name: /Open 103B attempt/ })

  // 60 loaded, 48 shown: only the client-side expander shows, with the
  // truthful count of 12, and the server fetch is dormant.
  const showMore = () => screen.queryByRole('button', { name: /more attempts/ })
  const loadMore = () => screen.queryByRole('button', { name: 'Load more dives' })
  expect(showMore()).toHaveTextContent('12')
  expect(loadMore()).toBeNull()

  await userEvent.click(showMore()!)
  expect(await screen.findAllByRole('button', { name: /Open 103B attempt/ })).toHaveLength(60)
  expect(showMore()).toBeNull()
  expect(loadMore()).not.toBeNull()

  // The server page takes over; its arrival reveals the rest in one step.
  await userEvent.click(loadMore()!)
  expect(await screen.findAllByRole('button', { name: /Open 103B attempt/ })).toHaveLength(120)
  expect(showMore()).toBeNull()
  expect(loadMore()).toBeNull()
}, 20000)

// ---- Open a code-card attempt beyond the loaded page ----

it('advances the manual Load-more cursor past the resumed depth', async () => {
  // Page cursors advance p2 → p3 → p4 during the saved-depth resume; a
  // later manual "Load more dives" must continue from the resume's deepest
  // cursor (p4) — re-hosting p2 would count and fetch rows already shown.
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    const cursor = config?.params?.cursor ?? null
    const page = (base: number, next: string | null) => ({
      data: { items: [dive(base, `${base}B`, 1), dive(base + 1, `${base + 1}B`, 1)], next_cursor: next },
    })
    if (!cursor) return Promise.resolve(page(1, 'p2'))
    if (cursor === 'p2') return Promise.resolve(page(101, 'p3'))
    if (cursor === 'p3') return Promise.resolve(page(201, 'p4'))
    return Promise.resolve(page(301, null))
  })
  const key = `dive-library-view:v1:${JSON.stringify([mockUser!.user_id, mockUser!.role, mockUser!.is_admin, ['1:OWNER']])}`
  sessionStorage.setItem(key, JSON.stringify({ p: 'scope=all', y: 0, d: { anchor: null, pages: 3 } }))
  renderAt('/dives')
  // The resume hosts pages 2 and 3 on top of page 1 (6 rows total).
  expect(await screen.findByRole('button', { name: /Open 202B attempt/ })).toBeInTheDocument()
  expect(screen.getAllByRole('button', { name: /Open .* attempt/ })).toHaveLength(6)
  // The manual control now anchors on p4: one click, one new page, no p2 redo.
  const loadMore = screen.getByRole('button', { name: 'Load more dives' })
  await userEvent.click(loadMore)
  expect(await screen.findByRole('button', { name: /Open 302B attempt/ })).toBeInTheDocument()
  const requests = (vi.mocked(api.get).mock.calls as unknown as Array<[string, { params?: { cursor?: string } }]>)
    .map(call => call[1]?.params?.cursor ?? null)
  expect(requests.filter(cursor => cursor === 'p2')).toHaveLength(1)
  expect(requests.filter(cursor => cursor === 'p3')).toHaveLength(1)
  expect(requests.filter(cursor => cursor === 'p4')).toHaveLength(1)
  expect(screen.getAllByRole('button', { name: /Open .* attempt/ })).toHaveLength(8)
})

it('holds the scroll anchor until the resumed depth finished walking', async () => {

  // Regression (verdict finding, repeated): on a COLD restore, page 1 loads
  // (loading=false) WHILE the resume walk is still ahead — the old code
  // consumed and clamped the saved anchor against partial content, losing
  // the full-depth position. This test fails on the old code: between page
  // 1 (and page 2 while the walk proceeds) the anchor must stay unconsumed.
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 6000 })
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  clearLibraryCache()
  const gates: Record<string, (value: unknown) => void> = {}
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    const cursor = config?.params?.cursor ?? null
    const page = (base: number, next: string | null) => ({
      data: { items: [dive(base, `${base}B`, 1), dive(base + 1, `${base + 1}B`, 1)], next_cursor: next },
    })
    if (!cursor) return Promise.resolve(page(1, 'p2'))
    if (cursor === 'p2') return new Promise(resolve => { gates.p2 = resolve })
    if (cursor === 'p3') return new Promise(resolve => { gates.p3 = resolve })
    return Promise.resolve(page(301, null))
  })
  saveWorkspace('scope=all', 5000, { anchor: null, pages: 3 })
  renderAt('/dives')
  // Page 1 rows paint while the resume walk is STILL PENDING: the anchor is
  // not consumed yet (old code failed HERE with a clamped scrollTo).
  await screen.findByRole('button', { name: /Open 2B attempt/ })
  await waitFor(() => expect(gates.p2).toBeDefined())
  expect(scrollSpy).not.toHaveBeenCalled()
  // The walk progresses page 2 (p2 →): still nothing consumed.
  gates.p2!({ data: { items: [dive(101, '101B', 1), dive(102, '102B', 1)], next_cursor: 'p3' } })
  await screen.findByRole('button', { name: /Open 102B attempt/ })
  await waitFor(() => expect(gates.p3).not.toBeUndefined())
  expect(scrollSpy).not.toHaveBeenCalled()
  // The walk finishes: the FINAL restore clamps against the full depth.
  gates.p3!({ data: { items: [dive(201, '201B', 1), dive(202, '202B', 1)], next_cursor: null } })
  await screen.findByRole('button', { name: /Open 202B attempt/ })
  await waitFor(() => expect(scrollSpy).toHaveBeenCalled())
  // 6000 - innerHeight = 5232 max; the 5000 anchor sits inside it.
  expect(scrollSpy.mock.calls[0][1]).toBe(5000)
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('opens a code-card attempt even when it is not on the loaded pages', async () => {
  vi.mocked(api.get).mockImplementation((url: string) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    if (url === '/api/v1/dives/library/codes') {
      return Promise.resolve({ data: {
        generated_at: '2026-07-10T10:00:00',
        codes: [{ ...codeSummary('103C', 99, [1]), recent: [{ id: 99, performance: 'G', score: 7, dive_datetime: '2026-07-05T10:00:00', height: '1m' }] }, codeSummary('101A', 3, [3])],
        activity: { current: { attempt_count: 3, session_count: 1, code_count: 2, median: 7 }, previous: { attempt_count: 0, session_count: 0, code_count: 0, median: null }, months: [], weeks: [] },
      } })
    }
    if (url === '/api/v1/dives/99') return Promise.resolve({ data: dive(99, '103C', 1) })
    return Promise.resolve({ data: { items: [dive(1, '103B', 1), dive(2, '103B', 1)], next_cursor: null } })
  })
  renderAt('/dives?view=codes&scope=all')
  expect(await screen.findByRole('button', { name: /Open 103C attempt from/ })).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: /Open 103C attempt from/ }))
  expect(await screen.findByText('Native player uuid-99')).toBeInTheDocument()
})

it('a fresh cache hit already holding the anchor restores the scroll without replaying pages', async () => {
  // WARM cache: the snapshot's rows end at its own nextCursor and ALREADY
  // contain the remembered anchor row. Replaying pages from that cursor
  // would fetch BEYOND the remembered depth (pages the user never loaded)
  // and then discard the saved scroll (finding b3ec9b9b). This test fails
  // on the old code: the walk fetched past the anchor and dropped the
  // scroll. The cold walk (anchor among later pages) keeps its bounded
  // replay — covered by the two resume tests above.
  vi.mocked(api.get).mockClear()
  clearLibraryCache()
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 6000 })
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  const accessKey = JSON.stringify([mockUser!.user_id, mockUser!.role, mockUser!.is_admin, ['1:OWNER']])
  // Cache key for the default (self) scope: the restored workspace carries
  // NO filter change (its params equal the bare URL's), so the restore
  // happens in ONE effect pass whose key matches — the library cache marks
  // a key mismatch by clearing itself, so the seeded snapshot must use the
  // exact key of the pass that will restore.
  const pageParamsKey = JSON.stringify({ limit: 100, diver_scope: 'self', height: '', performance: '', code_prefix: '', search_text: '', position_filter: '', modifier_filter: '' })
  const cacheKey = JSON.stringify([accessKey, 'paged', pageParamsKey])
  localStorage.setItem('dive-library-v1', JSON.stringify({
    key: cacheKey,
    snapshot: { dives: [dive(97, '202B', 1), dive(2, '103B', 1)], divers, savedAt: Date.now(), nextCursor: 'p2-new' },
  }))
  // The saved anchor (id 97) lives INSIDE the cached rows; the memory says
  // the remembered depth was 3 pages. The workspace params equal the bare
  // URL's (no filter to merge) so the single restore pass hits the cache.
  saveWorkspace('', 5000, { anchor: 97, pages: 3 })
  renderAt('/dives')
  expect(await screen.findByRole('button', { name: /Open 202B attempt/ })).toBeInTheDocument()
  // Restored WITHOUT any replay: no /dives/library page-request at all and
  // no cursor continuation — the cached content already covers the depth.
  const calls = vi.mocked(api.get).mock.calls as unknown as Array<[string, { params?: Record<string, string> }]>
  expect(calls.filter(([url]) => url === '/api/v1/dives/library')).toHaveLength(0)
  expect(calls.filter(([, config]) => config?.params?.cursor)).toHaveLength(0)
  // The saved scroll applies against the CACHED rows (finds its position).
  await waitFor(() => expect(scrollSpy).toHaveBeenCalled())
  expect(scrollSpy.mock.calls[0][1]).toBe(5000)
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('a twice-failed resume keeps the saved scroll unconsumed (no clamp on a partial page)', async () => {
  // COLD restore, page 2 rejects and its single bounded retry rejects too:
  // the failed walk FORFEITS the restore explicitly — the clamp must never
  // run against the incomplete page-1 content (finding 04fb83ad: the old
  // code released the hold and clamped anyway).
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 6000 })
  clearLibraryCache()
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  const gates: Array<(value: unknown) => void> = []
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    const cursor = config?.params?.cursor ?? null
    const page = (base: number, next: string | null) => ({
      data: { items: [dive(base, `${base}B`, 1), dive(base + 1, `${base + 1}B`, 1)], next_cursor: next },
    })
    if (!cursor) return Promise.resolve(page(1, 'p2'))
    return new Promise(resolve => { gates.push(resolve) })
  })
  saveWorkspace('scope=all', 5000, { anchor: null, pages: 3 })
  renderAt('/dives')
  await screen.findByRole('button', { name: /Open 2B attempt/ })
  // Release each p2 attempt AS IT appears (the bounded retry starts only
  // after the first attempt rejects): both must fail for the forgo.
  await waitFor(() => expect(gates.length).toBe(1))
  gates[0](Promise.reject(new Error('down')))
  await waitFor(() => expect(gates.length).toBe(2))
  gates[1](Promise.reject(new Error('down')))
  // The walk surfaces its error and the anchor is discarded explicitly —
  // never a scrollTo against the bare page-1 slice.
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('The dive library could not be loaded.'))
  await new Promise(resolve => setTimeout(resolve, 80))
  expect(scrollSpy).not.toHaveBeenCalled()
  // No p2/p3 rows were fabricated either.
  expect(screen.queryByRole('button', { name: /Open 101B attempt/ })).not.toBeInTheDocument()
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('the bounded retry saves the restore: a transient p2 drop walks on and restores the full depth', async () => {
  // The FIRST p2 read rejects; the bounded retry answers and the walk
  // continues to p3, re-reaches the saved anchor row and restores the
  // saved scroll (success walks and the warm-cache anchor keep working —
  // finding 04fb83ad).
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 6000 })
  clearLibraryCache()
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  let p2Attempts = 0
  vi.mocked(api.get).mockImplementation(async (url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    const cursor = config?.params?.cursor ?? null
    const page = (base: number, next: string | null) => ({
      data: { items: [dive(base, `${base}B`, 1), dive(base + 1, `${base + 1}B`, 1)], next_cursor: next },
    })
    if (!cursor) return Promise.resolve(page(1, 'p2'))
    if (cursor === 'p2') {
      p2Attempts += 1
      if (p2Attempts === 1) {
        await new Promise(resolve => setTimeout(resolve, 60))
        throw new Error('transient')
      }
      return Promise.resolve({ data: { items: [dive(101, '101B', 1), dive(102, '102B', 1)], next_cursor: 'p3' } })
    }
    if (cursor === 'p3') return Promise.resolve({ data: { items: [dive(201, '201B', 1), dive(202, '202B', 1)], next_cursor: null } })
    return Promise.resolve(page(301, null))
  })
  // The anchor row (202) lives in p3: the walk must cross the transient
  // failure to reach it.
  saveWorkspace('scope=all', 5000, { anchor: 202, pages: 4 })
  renderAt('/dives')
  expect(await screen.findByRole('button', { name: /Open 202B attempt/ })).toBeInTheDocument()
  // Full remembered depth restored → the clamp runs against it.
  await waitFor(() => expect(scrollSpy).toHaveBeenCalled())
  expect(scrollSpy.mock.calls[0][1]).toBe(5000)
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('a superseding pass forfeits the held anchor too (no clamp after the exchange)', async () => {
  // While p2 is held, a filter change starts a NEWER pass (page-1 re-keyed);
  // the held walk belongs to a dead epoch and, once released, must NOT let
  // the clamp run against the newer partial content.
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 6000 })
  clearLibraryCache()
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  let release: ((value: unknown) => void) | null = null
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    const cursor = config?.params?.cursor ?? null
    const page = (base: number, next: string | null) => ({
      data: { items: [dive(base, `${base}B`, 1), dive(base + 1, `${base + 1}B`, 1)], next_cursor: next },
    })
    if (!cursor) return Promise.resolve(page(1, 'p2'))
    return new Promise(resolve => { release = resolve })
  })
  saveWorkspace('scope=all', 5000, { anchor: null, pages: 3 })
  renderAt('/dives')
  await screen.findByRole('button', { name: /Open 2B attempt/ })
  await waitFor(() => expect(release).not.toBeNull())
  // A filter change re-keys the pass (search text → newer epoch) BEFORE p2
  // is released: the held walk is superseded (a fresh page-1 call with the
  // new q lands).
  await userEvent.type(screen.getByRole('textbox', { name: 'Search dives' }), 'back')
  await waitFor(() => {
    const libraryCalls = vi.mocked(api.get).mock.calls.filter(([url, config]) =>
      url === '/api/v1/dives/library' && (config as { params?: { cursor?: string } }) && !(config as { params?: { cursor?: string } }).params?.cursor)
    expect(libraryCalls.length).toBeGreaterThanOrEqual(2)
  }, { timeout: 3000 })
  release!({ data: { items: [dive(101, '101B', 1), dive(102, '102B', 1)], next_cursor: null } })
  await new Promise(resolve => setTimeout(resolve, 100))
  expect(scrollSpy).not.toHaveBeenCalled()
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('manual Load more stands down while the walk consumes the same cursor, then re-arms', async () => {
  // While resumeDepth is fetching page 2 (held), the manual control is
  // serialized (disabled, source-gated): a competing click cannot fire a
  // second p2 read whose out-of-order completion would rewind nextCursor
  // and miscount the depth (finding 736422cd). After the walk completes,
  // the control re-arms on the walk's DEEPEST cursor (p4), not page-1's.
  clearLibraryCache()
  const gates: Record<string, (value: unknown) => void> = {}
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    const cursor = config?.params?.cursor ?? null
    const page = (base: number, next: string | null) => ({
      data: { items: [dive(base, `${base}B`, 1), dive(base + 1, `${base + 1}B`, 1)], next_cursor: next },
    })
    if (!cursor) return Promise.resolve(page(1, 'p2'))
    if (cursor === 'p2') return new Promise(resolve => { gates.p2 = resolve })
    if (cursor === 'p3') return Promise.resolve({ data: { items: [dive(201, '201B', 1), dive(202, '202B', 1)], next_cursor: 'p4' } })
    return Promise.resolve({ data: { items: [dive(301, '301B', 1), dive(302, '302B', 1)], next_cursor: null } })
  })
  saveWorkspace('scope=all', 0, { anchor: null, pages: 3 })
  renderAt('/dives')
  await screen.findByRole('button', { name: /Open 2B attempt/ })
  await waitFor(() => expect(gates.p2).toBeDefined())
  // The walk holds p2: the manual control is serialized (disabled) and its
  // click cannot inject a competing p2 request.
  const more = screen.getByRole('button', { name: 'Load more dives' })
  await waitFor(() => expect(more).toBeDisabled())
  fireEvent.click(more)
  // The walk completes: p2 then p3 mount, the control re-arms on the
  // WALK's deepest cursor (p4), not page-1's.
  gates.p2!({ data: { items: [dive(101, '101B', 1), dive(102, '102B', 1)], next_cursor: 'p3' } })
  expect(await screen.findByRole('button', { name: /Open 102B attempt/ })).toBeInTheDocument()
  const reArmed = await waitFor(() => {
    const button = screen.getByRole('button', { name: 'Load more dives' })
    expect(button).not.toBeDisabled()
    return button
  })
  await userEvent.click(reArmed)
  await screen.findByRole('button', { name: /Open 302B attempt/ })
  // Exactly ONE p2 read happened in the whole exchange (the walk's own
  // held page) — the mid-walk click and the later re-arm both respected it.
  const cursorCalls = vi.mocked(api.get).mock.calls.filter(([url, config]) =>
    url === '/api/v1/dives/library' && (config as { params?: { cursor?: string } } | undefined)?.params?.cursor)
  expect(cursorCalls).toHaveLength(3) // p2 (walk) + p3 (walk) + p4 (manual)
})

it('a bare-URL restore whose filtered page hides the anchor still walks (stale closure cannot skip)', async () => {
  // A bare /dives restores the workspace's DIFFERENT filters (scope=all)
  // and then loads THE MATCHING page 1 — which does NOT contain the saved
  // anchor row (the stale BARE-scope cache does). The walk MUST actually
  // run to the remembered depth (paginated target): an anchor-skip read
  // from a stale closure would clamp against just page 1 (finding
  // cc205dbf).
  clearLibraryCache()
  const originalHeight = Object.getOwnPropertyDescriptor(document.documentElement, 'scrollHeight')
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, value: 6000 })
  const scrollSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  // Stale BARE-scope cache containing the anchor (id 97).
  const barePageParamsKey = JSON.stringify({ limit: 100, diver_scope: 'self', height: '', performance: '', code_prefix: '', search_text: '', position_filter: '', modifier_filter: '' })
  localStorage.setItem('dive-library-v1', JSON.stringify({
    key: JSON.stringify([JSON.stringify([mockUser!.user_id, mockUser!.role, mockUser!.is_admin, ['1:OWNER']]), 'paged', barePageParamsKey]),
    snapshot: { dives: [dive(97, '202B', 1), dive(2, '103B', 1)], divers, savedAt: Date.now(), nextCursor: 'p2-old' },
  }))
  // The workspace restores scope=all with a paginated depth (3 pages).
  saveWorkspace('scope=all', 5000, { anchor: 97, pages: 3 })
  const gates: Record<string, (value: unknown) => void> = {}
  vi.mocked(api.get).mockImplementation((url: string, config?: { params?: { cursor?: string } }) => {
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    const cursor = config?.params?.cursor ?? null
    const page = (base: number, next: string | null) => ({
      data: { items: [dive(base, `${base}B`, 1), dive(base + 1, `${base + 1}B`, 1)], next_cursor: next },
    })
    if (!cursor) return Promise.resolve(page(1, 'p2'))
    return new Promise(resolve => { gates[cursor] = resolve })
  })
  renderAt('/dives')
  // The matching (scope=all) page 1 mounts rows 1–2; row 97 is NOT among
  // them. If the anchor-skip wrongly fired, no cursor request ever lands.
  await screen.findByRole('button', { name: /Open 2B attempt/ })
  await waitFor(() => expect(gates.p2).toBeDefined())
  // The walk is REAL: page 2's held read proves the replay started.
  gates.p2!({ data: { items: [dive(101, '101B', 1), dive(102, '102B', 1)], next_cursor: 'p3' } })
  await waitFor(() => expect(gates.p3).toBeDefined())
  console.log('T1-after-p2', scrollSpy.mock.calls.length)
  gates.p3!({ data: { items: [dive(201, '201B', 1), dive(202, '202B', 1)], next_cursor: null } })
  // The walk finished (anchor unreachable in the bounded depth): the
  // anchor forfeits — NEVER a clamp against the partial page-1 content.
  await new Promise(resolve => setTimeout(resolve, 120))
  console.log('T2-after-p3', scrollSpy.mock.calls.length, JSON.stringify(scrollSpy.mock.calls))
  expect(scrollSpy).not.toHaveBeenCalled()
  scrollSpy.mockRestore()
  if (originalHeight) Object.defineProperty(document.documentElement, 'scrollHeight', originalHeight!)
})

it('the mobile view toggle marks only the active view (clips vs codes)', async () => {
  vi.mocked(api.get).mockImplementation(async (url: string) => {
    if (url === '/api/v1/dives/library/codes') {
      return Promise.resolve({ data: { generated_at: '2026-07-10T10:00:00', codes: [codeSummary('103C', 99, [1, 2])], activity: { current: { attempt_count: 3, session_count: 1, code_count: 2, median: 7 }, previous: { attempt_count: 0, session_count: 0, code_count: 0, median: null }, months: [], weeks: [] } } })
    }
    if (url === '/api/v1/shared-sessions') return Promise.resolve({ data: { items: [], next_cursor: null } })
    if (url === '/api/v1/divers') return Promise.resolve({ data: divers })
    return Promise.resolve({ data: { items: [dive(1, '103B', 1)], next_cursor: null } })
  })
  renderAt('/dives')
  const mobileViews = document.querySelector('.library-mobile-views') as HTMLElement
  const views = within(mobileViews)
  const clipsTab = await views.findByRole('button', { name: 'Clips' }, { timeout: LAZY_ROUTE_WAIT })
  const codesTab = views.getByRole('button', { name: 'By code' })
  expect(clipsTab).toHaveAttribute('aria-pressed', 'true')
  expect(codesTab).toHaveAttribute('aria-pressed', 'false')
  await userEvent.click(codesTab)
  expect(codesTab).toHaveAttribute('aria-pressed', 'true')
  expect(clipsTab).toHaveAttribute('aria-pressed', 'false')
  // Back to Clips: only Clips is pressed again.
  await userEvent.click(clipsTab)
  expect(clipsTab).toHaveAttribute('aria-pressed', 'true')
  expect(codesTab).toHaveAttribute('aria-pressed', 'false')
})

it('scopes calendar arrivals, including height options, and returns to the selected day', async () => {
  mockUser = { ...mockUser, features: { calendar: true } }
  renderAt('/dives?session=1&scope=all&day=2026-07-01')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  for (const path of ['/api/v1/dives/library', '/api/v1/dives/library/facets']) {
    expect(api.get).toHaveBeenCalledWith(path, expect.objectContaining({
      params: expect.objectContaining({ session_id: 1, diver_scope: 'all' }),
    }))
  }
  expect(screen.getByRole('link', { name: /Session ·/ })).toHaveAttribute('href', '/calendar?view=month&date=2026-07-01')
})

it('rejects a directly resolved clip from a different session', async () => {
  vi.mocked(api.get).mockImplementation(async (url: string) => {
    if (url === '/api/v1/divers') return { data: divers }
    if (url === '/api/v1/dives/123') return { data: { ...dive(123, '103B', 1), session_id: 9 } }
    return { data: { items: [], next_cursor: null } }
  })
  renderAt('/dives?scope=all&session=8&clip=123')
  await waitFor(() => expect(window.location.search).toBe('?scope=all&session=8'))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByRole('button', { name: /Open 103B attempt/ })).toBeNull()
})

it('resets search filters without leaving the calendar selection', async () => {
  renderAt('/dives?session=1&day=2026-07-01&dayOnly=1&height=1m')
  await screen.findAllByRole('button', { name: /Open .* attempt/ })
  const reset = screen.getAllByText('Reset filters')[0].closest('button')!
  fireEvent.click(reset)
  expect(window.location.search).toBe('?session=1&day=2026-07-01&dayOnly=1')
  expect(reset).toBeDisabled()
})
