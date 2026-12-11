import React from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import BatchDownload, { LINK_PAGE } from './BatchDownload'
import { saveDownloadBatch, startClipDownload } from '../services/clipDownloads'
import { TransferUnavailable, downloadToMemory } from '../services/transfers'
vi.mock('../services/clipDownloads', async (original) => ({
  ...(await original<typeof import('../services/clipDownloads')>()),
  saveDownloadBatch: vi.fn(),
  startClipDownload: vi.fn(),
}))
vi.mock('../services/transfers', async (original) => ({
  ...(await original<typeof import('../services/transfers')>()),
  downloadToMemory: vi.fn(),
}))

type Pending = {
  url: string
  signal: AbortSignal
  progress: (state: { received: number; total: number | null }, chunk: number) => void
  resolve: () => void
  reject: (reason: unknown) => void
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(saveDownloadBatch).mockResolvedValue([{ id: 9, name: 'dive-9.mp4', url: '/api/v1/dives/9/download' }])
  vi.mocked(downloadToMemory).mockResolvedValue(undefined)
})

it('accepts before downloading and retains a direct retry link', async () => {
  render(<React.StrictMode><MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter></React.StrictMode>)
  expect(await screen.findByText('Clips saved to your library')).toBeInTheDocument()
  expect(saveDownloadBatch).toHaveBeenCalledTimes(1)
  expect(saveDownloadBatch).toHaveBeenCalledWith('b', 7)
  await waitFor(() => expect(screen.getByRole('progressbar', { name: '1 of 1 clips downloaded' })).toHaveAttribute('aria-valuenow', '100'))
  expect(downloadToMemory).toHaveBeenLastCalledWith('/api/v1/dives/9/download', 'dive-9.mp4', expect.any(AbortSignal), expect.any(Function))
  expect(startClipDownload).not.toHaveBeenCalled()
  expect(screen.getByRole('link', { name: 'dive-9.mp4' })).toHaveAttribute('href', '/api/v1/dives/9/download')
})

it('never downloads when acceptance fails', async () => {
  vi.mocked(saveDownloadBatch).mockRejectedValue(new Error('Denied'))
  render(<MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter>)
  await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
  expect(downloadToMemory).not.toHaveBeenCalled()
  expect(startClipDownload).not.toHaveBeenCalled()
})

it('hands a clip to the browser when its storage cannot be read from the page', async () => {
  vi.mocked(downloadToMemory).mockRejectedValue(new TransferUnavailable('cors'))
  render(<MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter>)
  await waitFor(() => expect(startClipDownload).toHaveBeenCalledWith(expect.objectContaining({ id: 9 })))
  expect(await screen.findByText('1 clip sent to your browser’s downloads.')).toBeInTheDocument()
  expect(screen.getByRole('progressbar', { name: '1 of 1 clips handled' })).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('keeps saved clips and direct links when automatic downloading is unavailable', async () => {
  vi.mocked(downloadToMemory).mockRejectedValue(new TransferUnavailable('cors'))
  vi.mocked(startClipDownload).mockImplementation(() => { throw new Error('Browser unavailable') })
  render(<MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter>)
  expect((await screen.findAllByRole('alert'))[0]).toHaveTextContent('Automatic downloading is unavailable')
  expect(screen.getByRole('link', { name: 'dive-9.mp4' })).toBeInTheDocument()
})

it('never counts an unavailable clip as downloaded and retries only that one', async () => {
  vi.mocked(saveDownloadBatch).mockResolvedValue([
    { id: 1, name: 'dive-1.mp4', url: '/api/v1/dives/1/download' },
    { id: 2, name: 'dive-2.mp4', url: '/api/v1/dives/2/download' },
  ])
  vi.mocked(downloadToMemory).mockImplementation(async url => {
    if (url.includes('/2/')) throw new TransferUnavailable('Transfer failed: 503', 503)
  })
  render(<MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter>)
  expect(await screen.findByRole('alert')).toHaveTextContent('1 clip could not be downloaded.')
  expect(screen.getByRole('progressbar', { name: '1 of 2 clips downloaded' })).toBeInTheDocument()
  expect(startClipDownload).not.toHaveBeenCalled()  // an HTTP error is not a browser-fetchable file

  vi.mocked(downloadToMemory).mockResolvedValue(undefined)
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(screen.getByRole('progressbar', { name: '2 of 2 clips downloaded' })).toBeInTheDocument())
  expect(vi.mocked(downloadToMemory).mock.calls.filter(([url]) => url.includes('/2/'))).toHaveLength(2)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('paces browser fallbacks so the browser does not drop downloads', async () => {
  vi.useFakeTimers()
  try {
    vi.mocked(saveDownloadBatch).mockResolvedValue([1, 2, 3].map(id => ({ id, name: `dive-${id}.mp4`, url: `/api/v1/dives/${id}/download` })))
    vi.mocked(downloadToMemory).mockRejectedValue(new TransferUnavailable('cors'))
    render(<MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter>)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(startClipDownload).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(startClipDownload).toHaveBeenCalledTimes(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(startClipDownload).toHaveBeenCalledTimes(3)
  } finally {
    vi.useRealTimers()
  }
})

it('asks for a quality first, reports real progress, and pauses without downloading twice', async () => {
  const items = [1, 2, 3].map(id => ({
    id,
    name: `dive-${id}.mp4`,
    url: `/api/v1/dives/${id}/download`,
    light_url: `/api/v1/dives/${id}/download?quality=light`,
  }))
  vi.mocked(saveDownloadBatch).mockResolvedValue(items)
  const pending: Pending[] = []
  vi.mocked(downloadToMemory).mockImplementation((url, _name, signal, progress) => new Promise<void>((resolve, reject) => {
    pending.push({ url, signal, progress, resolve, reject })
    signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
  }))
  render(<MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter>)

  expect(await screen.findByText('Choose a quality to download your 3 clips.')).toBeInTheDocument()
  expect(downloadToMemory).not.toHaveBeenCalled()

  fireEvent.click(screen.getByRole('button', { name: 'Light (faster)' }))
  // Two clips in flight at once, both light.
  await waitFor(() => expect(pending).toHaveLength(2))
  expect(pending.map(p => p.url)).toEqual(['/api/v1/dives/1/download?quality=light', '/api/v1/dives/2/download?quality=light'])

  act(() => pending[0].progress({ received: 50, total: 100 }, 50))
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '17')  // half of one clip out of three

  await act(async () => { pending[0].resolve() })
  await waitFor(() => expect(pending).toHaveLength(3))

  // Pause: clips in flight stop and restart on resume; the finished one is not fetched again.
  fireEvent.click(screen.getByRole('button', { name: 'Pause' }))
  expect(pending[1].signal.aborted && pending[2].signal.aborted).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: 'Resume' }))
  await waitFor(() => expect(pending).toHaveLength(5))
  expect(pending.slice(3).map(p => p.url).sort()).toEqual([
    '/api/v1/dives/2/download?quality=light',
    '/api/v1/dives/3/download?quality=light',
  ])

  // Switching quality mid-batch applies to clips not started yet (none here) without restarting.
  fireEvent.click(screen.getByRole('button', { name: 'Original' }))
  await act(async () => { pending[3].resolve(); pending[4].resolve() })
  await waitFor(() => expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100'))
  expect(downloadToMemory).toHaveBeenCalledTimes(5)
  expect(screen.getByRole('button', { name: 'Download all again' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'dive-1.mp4' })).toHaveAttribute('href', '/api/v1/dives/1/download')
})

it('pages the manual links while the queue still covers every clip', async () => {
  const many = Array.from({ length: LINK_PAGE + 3 }, (_, index) => ({ id: index + 1, name: `dive-${index + 1}.mp4`, url: `/api/v1/dives/${index + 1}/download` }))
  vi.mocked(saveDownloadBatch).mockResolvedValue(many)
  render(<MemoryRouter><BatchDownload batchId="b" diverId={7} /></MemoryRouter>)
  await waitFor(() => expect(screen.getByRole('progressbar', { name: `${many.length} of ${many.length} clips downloaded` })).toBeInTheDocument())
  expect(screen.getAllByRole('link', { name: /^dive-\d+\.mp4$/ })).toHaveLength(LINK_PAGE)
  fireEvent.click(screen.getByRole('button', { name: 'Show more links (3 left)' }))
  expect(screen.getAllByRole('link', { name: /^dive-\d+\.mp4$/ })).toHaveLength(many.length)
})
