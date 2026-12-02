import { afterEach, expect, it, vi } from 'vitest'
import { MAX_IN_MEMORY_BYTES, TransferMeter, TransferUnavailable, downloadToFolder, downloadToMemory, formatRemaining, pickDownloadFolder } from './transfers'
import { aggregateDetection } from './sessionVideosApi'

afterEach(() => { vi.unstubAllGlobals() })

it('estimates time left from the measured speed', () => {
  let now = 0
  const meter = new TransferMeter(8000, () => now)
  expect(meter.eta(1000)).toBeNull()
  meter.add(0)
  now = 2000
  meter.add(2_000_000)  // 1 MB/s
  expect(meter.eta(10_000_000)).toBe(10)
})

it('formats remaining time without flicker', () => {
  expect(formatRemaining(null, 'en')).toBeNull()
  expect(formatRemaining(12, 'en')).toBe('15 sec')
  expect(formatRemaining(250, 'en')).toBe('5 min')
  expect(formatRemaining(3 * 3600 + 120, 'en')).toBe('3h 2m')
})

it('reads a clip with byte progress and saves it under its name', async () => {
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array(30))
      controller.enqueue(new Uint8Array(70))
      controller.close()
    },
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body, { headers: { 'content-length': '100', 'content-type': 'video/mp4' } })))
  const create = vi.fn(() => 'blob:clip')
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const seen: number[] = []
  await downloadToMemory('/api/v1/dives/9/download', 'dive-9.mp4', new AbortController().signal, state => seen.push(state.received))
  expect(seen).toEqual([0, 30, 100])
  expect(create).toHaveBeenCalledTimes(1)
  expect(click).toHaveBeenCalledTimes(1)
})

it('reports storage it cannot read so callers fall back to the browser', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
  await expect(downloadToMemory('/x', 'x.mp4', new AbortController().signal, () => {})).rejects.toBeInstanceOf(TransferUnavailable)
})

it('cancels a clip without a length header when the actual bytes exceed the memory cap', async () => {
  const chunk = new Uint8Array(MAX_IN_MEMORY_BYTES / 4)
  const cancel = vi.fn()
  const body = new ReadableStream({ pull: controller => controller.enqueue(chunk), cancel })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
  const reported: number[] = []
  await expect(downloadToMemory('/x', 'x.mp4', new AbortController().signal, state => reported.push(state.received)))
    .rejects.toMatchObject({ browserCanFetch: true })
  expect(reported[reported.length - 1]).toBe(MAX_IN_MEMORY_BYTES)
  expect(cancel).toHaveBeenCalledOnce()
})

it('keeps existing and previously downloaded files when recording names collide', async () => {
  const files = new Map<string, number>([['part.mov', 99]])
  const folder = {
    async getFileHandle(name: string, { create }: { create: boolean }) {
      if (!files.has(name) && !create) throw new DOMException('Missing', 'NotFoundError')
      return {
        async createWritable() {
          let received = 0
          return {
            async write(chunk: Uint8Array) { received += chunk.byteLength },
            async close() { files.set(name, received) },
            async abort() {},
          }
        },
      }
    },
  }
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(new Response(new Uint8Array(20)))
    .mockResolvedValueOnce(new Response(new Uint8Array(30))))
  await downloadToFolder(folder, '/first', 'part.mov', new AbortController().signal, () => {})
  await downloadToFolder(folder, '/second', 'part.mov', new AbortController().signal, () => {})
  expect([...files]).toEqual([['part.mov', 99], ['part (1).mov', 20], ['part (2).mov', 30]])
})

it('cancels the response if opening the destination file is denied', async () => {
  const cancel = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream({ cancel }))))
  const folder = {
    getFileHandle: vi.fn().mockRejectedValue(new DOMException('Denied', 'NotAllowedError')),
  }
  await expect(downloadToFolder(folder, '/file', 'part.mov', new AbortController().signal, () => {}))
    .rejects.toMatchObject({ browserCanFetch: true })
  expect(cancel).toHaveBeenCalledOnce()
})

it('distinguishes dismissing the folder picker from unavailable access', async () => {
  vi.stubGlobal('showDirectoryPicker', vi.fn()
    .mockRejectedValueOnce(new DOMException('Dismissed', 'AbortError'))
    .mockRejectedValueOnce(new DOMException('Unavailable', 'SecurityError')))
  await expect(pickDownloadFolder()).resolves.toBe('cancelled')
  await expect(pickDownloadFolder()).resolves.toBeNull()
})

it('sums a training into one detection bar weighted by recording length', () => {
  expect(aggregateDetection([{ status: 'complete', count: 3 }], [600])).toBeNull()
  const summary = aggregateDetection([
    { status: 'complete', count: 3 },
    { status: 'running', count: null, progress: 0.5, eta_seconds: 120 },
    { status: 'queued', count: null, eta_seconds: 300 },
    { status: 'idle', count: null },
  ], [600, 600, 1200, 900])
  expect(summary).toEqual({ done: 1, total: 3, progress: 900 / 2400, etaSeconds: 420 })
})
