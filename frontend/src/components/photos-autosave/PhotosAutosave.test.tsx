import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import PhotosAutosaveBanner from './PhotosAutosaveBanner'
import PhotosAutosaveSettings from './PhotosAutosaveSettings'
import * as service from '../../services/photosAutosave'
import { prepareBatch, shortcutActive, type AutosaveState } from '../../services/photosAutosave'

vi.mock('../../services/photosAutosave', async original => {
  const actual = await original<typeof import('../../services/photosAutosave')>()
  return {
    ...actual,
    getAutosave: vi.fn(),
    setAutosave: vi.fn(),
    listPending: vi.fn(),
    reportSaved: vi.fn(),
    createShortcutLink: vi.fn(),
    deleteShortcutLink: vi.fn(),
  }
})

const state = (over: Partial<AutosaveState> = {}): AutosaveState => ({
  available: true, enabled: true, pending: 2, shortcut: { linked: false }, ...over,
})
const video = (announced?: number) => ({
  ok: true,
  blob: async () => new Blob([new Uint8Array(4)], { type: 'video/mp4' }),
  headers: new Headers({
    'content-disposition': 'attachment; filename="dive-2026-12-19-7.mp4"',
    ...(announced ? { 'content-length': String(announced) } : {}),
  }),
}) as unknown as Response
const Toggle = ({ checked, onChange, label }: { checked: boolean; onChange: () => void; label: string }) =>
  <button type="button" role="switch" aria-checked={checked} aria-label={label} onClick={onChange} />

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  Object.defineProperty(navigator, 'share', { configurable: true, value: vi.fn().mockResolvedValue(undefined) })
  Object.defineProperty(navigator, 'canShare', { configurable: true, value: vi.fn().mockReturnValue(true) })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(video()))
})

it('prepares the waiting clips, opens one share sheet, then reports them saved', async () => {
  vi.mocked(service.getAutosave).mockResolvedValue(state())
  vi.mocked(service.listPending).mockResolvedValue({ pending: 2, clips: [
    { id: 7, name: 'dive-2026-12-19-7.mp4', url: '/api/v1/dives/7/download' },
    { id: 8, name: 'dive-2026-12-19-8.mp4', url: '/api/v1/dives/8/download' },
  ] })
  vi.mocked(service.reportSaved).mockResolvedValue({ ...state({ pending: 0 }), saved: 2 })
  render(<PhotosAutosaveBanner />)
  expect(await screen.findByRole('heading', { name: '2 new dives' })).toBeInTheDocument()
  expect(screen.getByText('Ready to save to Photos')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Prepare 2 videos' }))
  const save = await screen.findByRole('button', { name: 'Save 2 videos to Photos' })
  expect(fetch).toHaveBeenCalledWith('/api/v1/dives/7/download?for_share=true', expect.objectContaining({ credentials: 'same-origin' }))
  await act(async () => { fireEvent.click(save) })
  const files = vi.mocked(navigator.share).mock.calls[0][0]!.files!
  expect(files).toHaveLength(2)
  expect(service.reportSaved).toHaveBeenCalledWith([7, 8], undefined)
  await waitFor(() => expect(screen.queryByText('Ready to save to Photos')).not.toBeInTheDocument())
})

it('keeps the clips pending when the share sheet is closed', async () => {
  vi.mocked(service.getAutosave).mockResolvedValue(state({ pending: 1 }))
  vi.mocked(service.listPending).mockResolvedValue({ pending: 1, clips: [{ id: 7, name: 'dive-7.mp4', url: '/api/v1/dives/7/download' }] })
  vi.mocked(navigator.share).mockRejectedValueOnce(new DOMException('closed', 'AbortError'))
  render(<PhotosAutosaveBanner />)
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare the video' }))
  const save = await screen.findByRole('button', { name: 'Save to Photos' })
  await act(async () => { fireEvent.click(save) })
  expect(service.reportSaved).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: 'Save to Photos' })).toBeEnabled()
})

it('cancels while preparing and after, without saving anything', async () => {
  vi.mocked(service.getAutosave).mockResolvedValue(state({ pending: 1 }))
  vi.mocked(service.listPending).mockResolvedValue({ pending: 1, clips: [{ id: 7, name: 'dive-7.mp4', url: '/api/v1/dives/7/download' }] })
  let signal: AbortSignal | undefined
  vi.mocked(fetch).mockImplementationOnce((_url, init) => new Promise((_resolve, reject) => {
    signal = init?.signal ?? undefined
    signal?.addEventListener('abort', () => reject(new DOMException('stopped', 'AbortError')))
  }))
  render(<PhotosAutosaveBanner />)
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare the video' }))
  await act(async () => { fireEvent.click(await screen.findByRole('button', { name: 'Cancel' })) })
  expect(signal?.aborted).toBe(true)
  expect(screen.getByRole('button', { name: 'Prepare the video' })).toBeEnabled()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: 'Prepare the video' }))
  await screen.findByRole('button', { name: 'Save to Photos' })
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(screen.getByRole('button', { name: 'Prepare the video' })).toBeEnabled()
  expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument()
  expect(navigator.share).not.toHaveBeenCalled()
  expect(service.reportSaved).not.toHaveBeenCalled()
})

it('stays out of the way when off, when the Shortcut runs, or without file sharing', async () => {
  vi.mocked(service.getAutosave).mockResolvedValue(state({ enabled: false }))
  const { unmount } = render(<PhotosAutosaveBanner />)
  await waitFor(() => expect(service.getAutosave).toHaveBeenCalled())
  expect(screen.queryByText('Ready to save to Photos')).not.toBeInTheDocument()
  unmount()
  vi.mocked(service.getAutosave).mockResolvedValue(state({ shortcut: { linked: true, last_used_at: new Date().toISOString() } }))
  const second = render(<PhotosAutosaveBanner />)
  await waitFor(() => expect(service.getAutosave).toHaveBeenCalledTimes(2))
  expect(screen.queryByText('Ready to save to Photos')).not.toBeInTheDocument()
  second.unmount()
  Object.defineProperty(navigator, 'canShare', { configurable: true, value: undefined })
  render(<PhotosAutosaveBanner />)
  expect(service.getAutosave).toHaveBeenCalledTimes(2)
})

it('can be turned off and back on, and shows a new Shortcut link once', async () => {
  vi.mocked(service.getAutosave).mockResolvedValue(state({ pending: 0 }))
  vi.mocked(service.setAutosave).mockResolvedValueOnce(state({ enabled: false, pending: 0 })).mockResolvedValueOnce(state({ pending: 0 }))
  vi.mocked(service.createShortcutLink).mockResolvedValue({
    ...state({ pending: 0, shortcut: { linked: true } }), url: 'https://dives.example/api/v1/photos-autosave/shortcut/dph_secret',
  })
  render(<PhotosAutosaveSettings Toggle={Toggle} />)
  const toggle = await screen.findByRole('switch', { name: 'Save my new dives' })
  expect(toggle).toHaveAttribute('aria-checked', 'true')
  fireEvent.click(toggle)
  expect(service.setAutosave).toHaveBeenCalledWith(false)
  await waitFor(() => expect(screen.getByRole('switch', { name: 'Save my new dives' })).toHaveAttribute('aria-checked', 'false'))
  expect(screen.queryByRole('button', { name: 'Create my link' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('switch', { name: 'Save my new dives' }))
  expect(service.setAutosave).toHaveBeenLastCalledWith(true)
  expect(await screen.findByText('No dives waiting.')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Create my link' }))
  expect(await screen.findByDisplayValue('https://dives.example/api/v1/photos-autosave/shortcut/dph_secret')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Install the Shortcut' })).toHaveAttribute('href', '/shortcuts/Dive%20Analyser%20Photos.shortcut')
})

it('prepares every waiting clip for one share sheet, skipping clips not ready', async () => {
  const clips = Array.from({ length: 60 }, (_, i) => ({ id: i + 1, name: `dive-${i + 1}.mp4`, url: `/c/${i + 1}` }))
  const fetcher = vi.fn(async (url: string) => (url.startsWith('/c/2?') ? { ok: false } as Response : video()))
  const progress = vi.fn()
  const batch = await prepareBatch(clips, fetcher as unknown as typeof fetch, progress)
  expect(batch.ids).toHaveLength(49)
  expect(batch.ids.slice(0, 3)).toEqual([1, 3, 4])
  expect(batch.skipped).toBe(1)
  expect(fetcher).toHaveBeenCalledTimes(50)
  expect(progress).toHaveBeenLastCalledWith(50, 50)
})

it('stops at the size budget without reading the clip that would exceed it', async () => {
  const clips = Array.from({ length: 6 }, (_, i) => ({ id: i + 1, name: `dive-${i + 1}.mp4`, url: `/c/${i + 1}` }))
  const responses: Response[] = []
  const big = vi.fn(async () => {
    const response = video(200 * 1024 * 1024)
    vi.spyOn(response, 'blob')
    Object.defineProperty(response, 'body', { value: { cancel: vi.fn().mockResolvedValue(undefined) } })
    responses.push(response)
    return response
  })
  expect((await prepareBatch(clips, big as unknown as typeof fetch)).ids).toEqual([1, 2])
  expect(big).toHaveBeenCalledTimes(3)
  expect(responses[2].blob).not.toHaveBeenCalled()
  expect(responses[2].body!.cancel).toHaveBeenCalled()
})

it('stops asking once the Shortcut saved something recently', () => {
  expect(shortcutActive(state({ shortcut: { linked: true, last_used_at: '2026-01-04T00:00:00Z' } }), Date.parse('2026-01-05T00:00:00Z'))).toBe(true)
  expect(shortcutActive(state({ shortcut: { linked: true, last_used_at: '2026-01-01T00:00:00Z' } }), Date.parse('2026-01-04T00:00:00Z'))).toBe(false)
})
