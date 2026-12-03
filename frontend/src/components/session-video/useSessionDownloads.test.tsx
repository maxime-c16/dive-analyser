import { act, renderHook } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { useSessionDownloads } from './useSessionDownloads'
import { startBrowserDownload } from '../../services/clipDownloads'
import { TransferUnavailable, downloadToFolder, pickDownloadFolder } from '../../services/transfers'
import { prepareSessionDownload, type SessionVideoInfo } from '../../services/sessionVideosApi'

vi.mock('../../services/clipDownloads', async original => ({ ...await original<typeof import('../../services/clipDownloads')>(), startBrowserDownload: vi.fn() }))
vi.mock('../../services/transfers', async original => ({
  ...await original<typeof import('../../services/transfers')>(),
  canStreamToDisk: () => true,
  pickDownloadFolder: vi.fn(async () => ({})),
  downloadToFolder: vi.fn(),
}))
vi.mock('../../services/sessionVideosApi', async original => ({
  ...await original<typeof import('../../services/sessionVideosApi')>(),
  prepareSessionDownload: vi.fn(async (id: number) => `https://storage.test/${id}`),
}))

const video = { id: 5, filename: 'part1.mov', size_bytes: 1000 } as SessionVideoInfo
beforeEach(() => { vi.clearAllMocks() })

it('streams a training into the chosen folder with byte progress', async () => {
  vi.mocked(downloadToFolder).mockImplementation(async (_folder, _url, _name, _signal, progress) => {
    progress({ received: 400, total: 1000 }, 400)
  })
  const { result } = renderHook(() => useSessionDownloads('/page', [video], null, 1, 1000))
  const onError = vi.fn()
  await act(async () => { await result.current.start(undefined, onError) })
  expect(downloadToFolder).toHaveBeenCalledWith(expect.anything(), 'https://storage.test/5', 'part1.mov', expect.any(AbortSignal), expect.any(Function))
  expect(onError).not.toHaveBeenCalled()
  expect(startBrowserDownload).not.toHaveBeenCalled()
  expect(result.current.result?.kind).toBe('saved')
})

it('hands a file to the browser when the storage refuses this page', async () => {
  vi.mocked(downloadToFolder).mockRejectedValue(new TransferUnavailable('cors'))
  const { result } = renderHook(() => useSessionDownloads('/page', [video], null, 1, 1000))
  const onError = vi.fn()
  await act(async () => { await result.current.start(undefined, onError) })
  expect(startBrowserDownload).toHaveBeenCalledWith('https://storage.test/5')
  expect(result.current.result?.kind).toBe('browser')
  expect(onError).not.toHaveBeenCalled()
})

it('does not request downloads when the user dismisses the folder picker', async () => {
  vi.mocked(pickDownloadFolder).mockResolvedValueOnce('cancelled')
  const { result } = renderHook(() => useSessionDownloads('/page', [video], null, 1, 1000))
  const onError = vi.fn()
  await act(async () => { await result.current.start(undefined, onError) })
  expect(prepareSessionDownload).not.toHaveBeenCalled()
  expect(startBrowserDownload).not.toHaveBeenCalled()
  expect(onError).not.toHaveBeenCalled()
  expect(result.current.download).toBeNull()
})

it('keeps already written bytes in the progress total when resuming', async () => {
  vi.useFakeTimers()
  try {
    const second = { ...video, id: 6, filename: 'part2.mov' }
    vi.mocked(downloadToFolder)
      .mockImplementationOnce(async (_folder, _url, _name, _signal, progress) => {
        progress({ received: 1000, total: 1000 }, 1000)
      })
      .mockRejectedValueOnce(new TransferUnavailable('Temporary HTTP error', 503))
    const { result } = renderHook(() => useSessionDownloads('/page', [video, second], null, 2, 2000))
    const onError = vi.fn()
    await act(async () => {
      const request = result.current.start(undefined, onError)
      await vi.advanceTimersByTimeAsync(1000)
      await request
    })
    expect(onError).toHaveBeenCalledWith(1)

    let finish!: () => void
    vi.mocked(downloadToFolder).mockImplementationOnce((_folder, _url, _name, _signal, progress) => {
      progress({ received: 500, total: 1000 }, 500)
      return new Promise<void>(resolve => { finish = resolve })
    })
    let resumed!: Promise<void>
    await act(async () => { resumed = result.current.start(undefined, onError) })
    expect(result.current.download).toMatchObject({
      kind: 'batch', requested: 1, bytes: { received: 1500, total: 2000 },
    })
    await act(async () => { finish(); await resumed })
    expect(vi.mocked(downloadToFolder).mock.calls.map(call => call[1]))
      .toEqual(['https://storage.test/5', 'https://storage.test/6', 'https://storage.test/6'])
  } finally {
    vi.useRealTimers()
  }
})

it('ignores a progress callback that arrives after the batch is stopped', async () => {
  let lateProgress!: () => void
  let finish!: () => void
  vi.mocked(downloadToFolder).mockImplementationOnce((_folder, _url, _name, _signal, progress) => {
    lateProgress = () => progress({ received: 500, total: 1000 }, 500)
    return new Promise<void>(resolve => { finish = resolve })
  })
  const { result } = renderHook(() => useSessionDownloads('/page', [video], null, 1, 1000))
  const onError = vi.fn()
  let request!: Promise<void>
  await act(async () => { request = result.current.start(undefined, onError) })
  act(() => result.current.stop())
  expect(result.current.download).toBeNull()
  act(lateProgress)
  expect(result.current.download).toBeNull()
  await act(async () => { finish(); await request })
  expect(onError).not.toHaveBeenCalled()
})
