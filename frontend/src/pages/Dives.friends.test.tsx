import { render, screen, waitFor } from '@testing-library/react'
import { BrowserRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import Dives from './Dives'
import { api } from '../services/api'
import { clearLibraryCache } from '../services/libraryCache'
import { getMediaStatus } from '../services/mediaApi'

// Diver 1 is the viewer (an admin, whose library opens on "My dives").
vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { user_id: 5, role: 'owner', is_admin: true, divers: [{ diver_id: 1, access_kind: 'OWNER' }], features: {} } }),
  isFriend: () => false,
}))
vi.mock('../services/api', () => ({ api: { get: vi.fn() } }))
vi.mock('../services/mediaApi', () => ({ getMediaStatus: vi.fn() }))
vi.mock('../components/DiveVideoPlayer', () => ({ default: ({ videoUuid }: { videoUuid: string }) => <div>Native player {videoUuid}</div> }))

const person = (diver_id: number, display_name: string) => ({ diver_id, display_name, user_id: diver_id + 10, avatar_url: null, avatar_hud: 'reticle' })
const dive = (id: number, code: string, diverId: number, options: Record<string, unknown> = {}) => ({
  id, dive_code: code, diver_id: diverId, performance: 'G', performance_numeric: 3, height: '3m', dive_datetime: '2026-12-05T10:23:14',
  session_id: 1, is_lineup: false, is_sync: false, platform_type: 'springboard', position: code.slice(-1), official_dd: 1.5,
  phase1_performance: 'G', phase2_performance: 'G', video_uuid: `uuid-${id}`, person_name: 'Mat', divers: [person(diverId, 'Mat')], ...options,
})
const mine = dive(1, '101B', 1, { person_name: 'Me', divers: [person(1, 'Me')] })
const synchro = dive(2, '301B', 2, { is_sync: true, performance: 'P', divers: [person(2, 'Mat'), person(1, 'Me')] })
const theirs = dive(3, '405C', 2)
const single = vi.fn()
let list = [mine, synchro, theirs]

beforeEach(() => {
  sessionStorage.clear()
  clearLibraryCache()
  vi.mocked(getMediaStatus).mockResolvedValue({ poster_url: null, playback_url: null } as never)
  list = [mine, synchro, theirs]
  single.mockReset()
  vi.mocked(api.get).mockImplementation(async (url: string) => {
    if (url === '/api/v1/divers') return { data: [] }
    if (/^\/api\/v1\/dives\/\d+$/.test(url)) { single(url); return { data: theirs } }
    return { data: { items: list, next_cursor: null } }
  })
})

function open(search: string) {
  window.history.replaceState(null, '', `/dives${search}`)
  return render(<BrowserRouter><Dives /></BrowserRouter>)
}
const card = (code: string) => screen.queryAllByRole('button', { name: new RegExp(`Open ${code} attempt`) })

it('keeps a synchro stored under the partner in "My dives"', async () => {
  open('')
  await waitFor(() => expect(card('301B')).not.toHaveLength(0))
  expect(card('101B')).not.toHaveLength(0)
  expect(card('405C')).toHaveLength(0)
})

it('opens a linked dive whoever dived, unless "My dives" was asked for', async () => {
  list = [mine, synchro]
  const page = open('?clip=3')
  expect(await screen.findByText('Native player uuid-3')).toBeInTheDocument()
  expect(single).toHaveBeenCalledWith('/api/v1/dives/3')
  page.unmount()
  open('?clip=3&scope=self')
  await waitFor(() => expect(window.location.search).not.toContain('clip='))
  expect(screen.queryByText('Native player uuid-3')).toBeNull()
})

it('finds a diver by name, and the words the app itself uses', async () => {
  for (const [q, found, missing] of [
    ['mat', ['301B', '405C'], ['101B']], ['me synchro', ['301B'], ['101B', '405C']],
    ['Synchronisé', ['301B'], ['101B', '405C']], ['parfait', ['301B'], ['101B', '405C']], ['bon', ['101B', '405C'], ['301B']],
  ] as const) {
    const page = open(`?scope=all&q=${encodeURIComponent(q)}`)
    for (const code of found) await waitFor(() => expect(card(code), `${q}: ${code}`).not.toHaveLength(0))
    for (const code of missing) expect(card(code), `${q}: ${code}`).toHaveLength(0)
    page.unmount()
  }
  const sent = vi.mocked(api.get).mock.calls.map(([, config]) => (config as { params?: Record<string, unknown> })?.params)
  expect(sent).toContainEqual(expect.objectContaining({ search_text: 'ME', sync_filter: true }))
  expect(sent).toContainEqual(expect.objectContaining({ search_text: '', performance: 'P' }))
})

it('shows when the dive happened here, not in UTC', async () => {
  open('?view=list&scope=all&q=101B')
  expect((await screen.findAllByText(/11:23/)).length).toBeGreaterThan(0)
  expect(screen.queryByText(/10:23/)).toBeNull()
})
