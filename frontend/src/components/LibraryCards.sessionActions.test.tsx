import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import { LibraryCardGrid } from './LibraryCards'
import { api } from '../services/api'
import { startSessionDownload } from '../services/sessionVideosApi'
import { startClipDownload } from '../services/clipDownloads'
import type { Attempt } from '../utils/attemptPresentation'

vi.mock('../services/api', () => ({ api: { get: vi.fn(), post: vi.fn() } }))
vi.mock('../services/sessionVideosApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/sessionVideosApi')>()),
  startSessionDownload: vi.fn(),
}))
vi.mock('../services/clipDownloads', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/clipDownloads')>()),
  startClipDownload: vi.fn(),
}))

const attempt = (patch: Partial<Attempt>): Attempt => ({
  id: 1, dive_code: '5122D', performance: 'G', performance_numeric: 4, height: '1m',
  dive_datetime: '2026-10-18T17:23:00', session_id: 1, is_lineup: false, is_sync: false,
  platform_type: 'springboard', official_dd: 1.9, raw_caption: '5122D G', video_uuid: 'uuid-1', can_manage: true, ...patch,
})

const video = {
  id: 311, session_id: 31, filename: 'seance.mp4', can_share: true, recorded_at: null,
  recorded_date: '2026-10-18', duration_seconds: 600, size_bytes: 1000, codec_string: null,
  audio_codec_string: null, video_codec: null, color_transfer: null, width: null, height: null,
  fps: null, bit_rate: null,
}
const session = {
  session_id: 31, date: '2026-10-18', videos: [video], video_count: 1,
  total_duration: 600, total_bytes: 1000, has_more: false, can_manage: true,
}

beforeEach(() => {
  vi.clearAllMocks()
  // Same share payload shape as the session page's share sheet.
  vi.mocked(api.post).mockResolvedValue({ data: { path: '/share/session/31#tok' } })
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
  })
})

it('shows glyphs on every day; the share target follows the day content', () => {
  render(
    <MemoryRouter>
      <LibraryCardGrid
        attempts={[attempt({}), attempt({ id: 2, dive_datetime: '2026-10-17T11:00:00' })]}
        onOpen={vi.fn()}
        sessions={[session]}
      />
    </MemoryRouter>,
  )
  const [sessionDay, divesOnlyDay] = screen.getAllByRole('region')
  // Both lines carry the dynamic download glyph…
  expect(within(sessionDay).getByRole('button', { name: 'Download the session' })).toBeInTheDocument()
  expect(within(divesOnlyDay).getByRole('button', { name: 'Download the clips' })).toBeInTheDocument()
  // …and the share glyph: the session link on the Séance day, the most
  // recent dive's link on the clips-only day.
  expect(within(sessionDay).getByRole('button', { name: 'Copy the session share link' })).toBeInTheDocument()
  expect(within(divesOnlyDay).getByRole('button', { name: 'Copy the dive share link' })).toBeInTheDocument()
})

it('hides the share glyph when nothing in the day is manageable', () => {
  render(
    <MemoryRouter>
      <LibraryCardGrid
        attempts={[attempt({ video_uuid: null, can_manage: true })]}
        onOpen={vi.fn()}
        sessions={[]}
      />
    </MemoryRouter>,
  )
  const [onlyDay] = screen.getAllByRole('region')
  // Nothing downloadable and nothing shareable: the line keeps only the
  // (disabled) download glyph.
  expect(within(onlyDay).getByRole('button', { name: 'Download the clips' })).toBeDisabled()
  expect(within(onlyDay).queryByRole('button', { name: /share link/i })).toBeNull()
})

it('a clips-only day shares its most recent dive through the dive shares POST', async () => {
  vi.mocked(api.post).mockResolvedValueOnce({ data: { path: '/share/2#tok' } })
  render(
    <MemoryRouter>
      <LibraryCardGrid
        attempts={[attempt({}), attempt({ id: 2, dive_datetime: '2026-10-17T11:00:00' })]}
        onOpen={vi.fn()}
        sessions={[session]}
      />
    </MemoryRouter>,
  )
  const [, divesOnlyDay] = screen.getAllByRole('region')
  await userEvent.click(within(divesOnlyDay).getByRole('button', { name: 'Copy the dive share link' }))
  await waitFor(() => expect(api.post).toHaveBeenCalledWith('/api/v1/dives/2/shares'))
  await waitFor(() =>
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      new URL('/share/2#tok', window.location.origin).href,
    ),
  )
  expect(await screen.findByText('Share link copied')).toBeInTheDocument()
})

it('share copies the absolute link built from the session shares POST and flips to a check', async () => {
  render(
    <MemoryRouter>
      <LibraryCardGrid attempts={[attempt({})]} onOpen={vi.fn()} sessions={[session]} />
    </MemoryRouter>,
  )
  await userEvent.click(screen.getByRole('button', { name: 'Copy the session share link' }))
  await waitFor(() => expect(api.post).toHaveBeenCalledWith('/api/v1/shared-sessions/31/shares'))
  await waitFor(() =>
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      new URL('/share/session/31#tok', window.location.origin).href,
    ),
  )
  // Visible feedback: the glyph flips to a check, announced to readers.
  expect(await screen.findByText('Share link copied')).toBeInTheDocument()
})

it('session day downloads the bundle primary video exactly like the session page', async () => {
  render(
    <MemoryRouter>
      <LibraryCardGrid attempts={[attempt({})]} onOpen={vi.fn()} sessions={[session]} />
    </MemoryRouter>,
  )
  await userEvent.click(screen.getByRole('button', { name: 'Download the session' }))
  await waitFor(() => expect(startSessionDownload).toHaveBeenCalledWith(311, expect.any(AbortSignal)))
  expect(startClipDownload).not.toHaveBeenCalled()
})

it('clips-only day downloads each dive video one at a time, 1 s apart, skipping videoless dives', async () => {
  vi.useFakeTimers()
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
  try {
    const videoless = attempt({ id: 3, dive_datetime: '2026-10-18T15:00:00', video_uuid: null })
    render(
      <MemoryRouter>
        <LibraryCardGrid attempts={[attempt({}), attempt({ id: 2, dive_datetime: '2026-10-18T16:00:00' }), videoless]} onOpen={vi.fn()} />
      </MemoryRouter>,
    )
    await act(async () => {
      await user.click(screen.getByRole('button', { name: 'Download the clips' }))
    })
    // First clip hands off immediately, the next one 1 s later.
    expect(startClipDownload).toHaveBeenCalledTimes(1)
    expect(startClipDownload).toHaveBeenCalledWith({ id: 1, name: 'dive-1.mp4', url: '/api/v1/dives/1/download' })
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(startClipDownload).toHaveBeenCalledTimes(2)
    expect(startClipDownload).toHaveBeenCalledWith({ id: 2, name: 'dive-2.mp4', url: '/api/v1/dives/2/download' })
    // The videoless dive is skipped, never downloaded.
    expect(startClipDownload).not.toHaveBeenCalledWith(expect.objectContaining({ id: 3 }))
  } finally {
    vi.useRealTimers()
  }
})

it('acts on the first (most recent) bundle when a day holds several', async () => {
  const older = { ...session, session_id: 30, videos: [{ ...video, id: 301, session_id: 30 }] }
  render(
    <MemoryRouter>
      <LibraryCardGrid attempts={[attempt({})]} onOpen={vi.fn()} sessions={[session, older]} />
    </MemoryRouter>,
  )
  await userEvent.click(screen.getByRole('button', { name: 'Download the session' }))
  await waitFor(() => expect(startSessionDownload).toHaveBeenCalledWith(311, expect.any(AbortSignal)))
})
