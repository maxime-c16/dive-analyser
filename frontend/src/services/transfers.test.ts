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
  now += 16_000
  expect(meter.eta(10_000_000)).toBeNull()
  meter.add(100_000)
  expect(meter.eta(10_000_000)).toBeNull()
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

it.each([
  [{ 'content-disposition': 'attachment; filename="dive-2026-10-10-9.mov"' }, 'dive-2026-10-10-9.mov'],
  [{ 'content-type': 'video/quicktime' }, 'dive-9.mov'],
] satisfies [Record<string, string>, string][])('keeps the original video extension', async (headers, expected) => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new Uint8Array([5]), { headers })))
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:clip'), revokeObjectURL: vi.fn() }))
  const names: string[] = []
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    names.push(this.download)
  })
  await downloadToMemory('/x', 'dive-9.mp4', new AbortController().signal, () => {})
  expect(names).toEqual([expected])
})

it('hands off a clip when neither the attachment filename nor the response type is usable', async () => {
  const cancel = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream({ cancel }), {
    headers: { 'content-type': 'application/octet-stream' },
  })))
  await expect(downloadToMemory('/x', 'dive-9.mp4', new AbortController().signal, () => {}))
    .rejects.toMatchObject({ browserCanFetch: true })
  expect(cancel).toHaveBeenCalledOnce()
})

it('reports storage it cannot read so callers fall back to the browser', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
  await expect(downloadToMemory('/x', 'x.mp4', new AbortController().signal, () => {})).rejects.toBeInstanceOf(TransferUnavailable)
})

it('cancels a clip without a length header when the actual bytes exceed the memory cap', async () => {
  const chunk = new Uint8Array(MAX_IN_MEMORY_BYTES / 4)
  const cancel = vi.fn()
  const body = new ReadableStream({ pull: controller => controller.enqueue(chunk), cancel })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body, { headers: { 'content-type': 'video/mp4' } })))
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
        async getFile() { return new File([], name) },
        async isSameEntry() { return false },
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
    async removeEntry(name: string) { files.delete(name) },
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
    removeEntry: vi.fn(),
  }
  await expect(downloadToFolder(folder, '/file', 'part.mov', new AbortController().signal, () => {}))
    .rejects.toMatchObject({ browserCanFetch: true })
  expect(cancel).toHaveBeenCalledOnce()
})

it('cleans up the new folder entry when cancellation lands during a write', async () => {
  let finishWrite!: () => void
  let started!: () => void
  const writing = new Promise<void>(resolve => { started = resolve })
  const writable = {
    write: vi.fn(() => new Promise<void>(resolve => { finishWrite = resolve; started() })),
    close: vi.fn(),
    abort: vi.fn().mockResolvedValue(undefined),
  }
  const handle = {
    getFile: async () => new File([], 'part (1).mov'),
    isSameEntry: async (other: unknown) => other === handle,
    createWritable: async () => writable,
  }
  const folder = {
    getFileHandle: vi.fn()
      .mockResolvedValueOnce({})  // Existing part.mov must be preserved.
      .mockRejectedValueOnce(new DOMException('Missing', 'NotFoundError'))
      .mockResolvedValue(handle),
    removeEntry: vi.fn(),
  }
  const controller = new AbortController()
  const progress = vi.fn()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new Uint8Array([5]))))
  const transfer = downloadToFolder(folder, '/file', 'part.mov', controller.signal, progress)
  await writing
  controller.abort()
  finishWrite()
  await expect(transfer).rejects.toMatchObject({ name: 'AbortError' })
  expect(progress).toHaveBeenCalledOnce()
  expect(writable.close).not.toHaveBeenCalled()
  expect(writable.abort).toHaveBeenCalledOnce()
  expect(folder.removeEntry).toHaveBeenCalledOnce()
  expect(folder.removeEntry).toHaveBeenCalledWith('part (1).mov')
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
  expect(summary).toEqual({ done: 1, total: 3, progress: 900 / 2400, etaSeconds: 420, running: 1, queued: 1 })
})
