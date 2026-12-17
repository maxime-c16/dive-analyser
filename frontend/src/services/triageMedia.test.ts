import { afterEach, describe, expect, it, vi } from 'vitest'
import { createTriageMediaStore, type TriageMediaOptions } from './triageMedia'

type Call = { url: string; range: string | undefined; ifRange?: string }

/** A fake server: files by URL, optional failure plan per call. */
function server(files: Record<string, Uint8Array>, plan: Array<'drop-mid' | 'error' | '404' | 'ok'> = []) {
  const calls: Call[] = []
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const headers = init?.headers as Record<string, string> | undefined
    const range = headers?.Range
    calls.push({ url, range, ...(headers?.['If-Range'] ? { ifRange: headers['If-Range'] } : {}) })
    const step = plan.shift() ?? 'ok'
    if (step === 'error') throw new TypeError('network')
    const file = files[url]
    if (step === '404' || !file) return new Response('{}', { status: 404 })
    const start = range ? Number(/bytes=(\d+)-/.exec(range)?.[1] ?? 0) : 0
    const body = file.subarray(start)
    const half = Math.floor(body.length / 2)
    let pulls = 0
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulls += 1
        if (pulls === 1) controller.enqueue(body.subarray(0, half))
        else if (step === 'drop-mid') controller.error(new TypeError('connection lost'))
        else {
          controller.enqueue(body.subarray(half))
          controller.close()
        }
      },
    })
    return new Response(stream, {
      status: range ? 206 : 200,
      headers: {
        'Content-Type': 'video/mp4',
        'Content-Length': String(body.length),
        ETag: '"v1"',
        ...(range ? { 'Content-Range': `bytes ${start}-${file.length - 1}/${file.length}` } : {}),
      },
    })
  })
  return { calls, fetchImpl: fetchImpl as unknown as typeof fetch }
}

const bytes = (n: number, seed = 1) => Uint8Array.from({ length: n }, (_, i) => (i * seed) % 251)

function makeStore(overrides: TriageMediaOptions) {
  let next = 0
  const revoked: string[] = []
  const store = createTriageMediaStore({
    openCache: null,
    backoffMs: [10, 10, 10],
    createObjectURL: () => `blob:test/${next++}`,
    revokeObjectURL: (url) => revoked.push(url),
    isOnline: () => true,
    ...overrides,
  })
  return { store, revoked }
}

async function until(check: () => boolean, ms = 2_000) {
  const start = Date.now()
  while (!check()) {
    if (Date.now() - start > ms) throw new Error('timed out')
    await new Promise((resolve) => setTimeout(resolve, 5))
  }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('triage media store', () => {
  it('limits progress notifications without losing bytes or delaying completion', async () => {
    vi.spyOn(performance, 'now').mockReturnValue(10)
    const fetchImpl = async () => new Response(new ReadableStream({
      start(controller) {
        for (let i = 0; i < 100; i++) controller.enqueue(bytes(10))
        controller.close()
      },
    }))
    const { store } = makeStore({ fetchImpl })
    const listener = vi.fn()
    store.subscribe(listener)
    store.want(['/active', '/ahead'])
    await until(() => store.get('/ahead')?.status === 'ready')
    for (const url of ['/active', '/ahead']) {
      expect(store.get(url)).toMatchObject({ status: 'ready', loaded: 1000 })
    }
    expect(listener.mock.calls.length).toBeLessThan(10)
    store.dispose()
  })

  it('keeps preparing the queue when the first request hangs with two download slots', async () => {
    const { fetchImpl } = server({ '/next': bytes(10), '/third': bytes(20) })
    const { store } = makeStore({
      concurrency: 2,
      fetchImpl: (input, init) => input === '/slow'
        ? new Promise<Response>((_, reject) => init?.signal?.addEventListener('abort', () => reject(new Error('aborted'))))
        : fetchImpl(input, init),
    })
    try {
      store.want(['/slow', '/next', '/third'])
      await until(() => store.get('/third')?.status === 'ready')
      expect(store.get('/slow')?.status).toBe('loading')
      expect(store.get('/next')?.status).toBe('ready')
    } finally {
      store.dispose()
    }
  })

  it('downloads wanted clips one at a time, in queue order', async () => {
    const { calls, fetchImpl } = server({ '/a': bytes(100), '/b': bytes(80), '/c': bytes(60) })
    const { store } = makeStore({ fetchImpl })
    store.want(['/a', '/b', '/c'])
    await until(() => store.get('/c')?.status === 'ready')
    expect(calls.map((call) => call.url)).toEqual(['/a', '/b', '/c'])
    expect(store.get('/a')).toMatchObject({ status: 'ready', loaded: 100, total: 100, objectUrl: 'blob:test/0' })
  })

  it('resumes a dropped download where it stopped instead of starting over', async () => {
    const file = bytes(1_000, 7)
    const { calls, fetchImpl } = server({ '/a': file }, ['drop-mid', 'ok'])
    const fetched = vi.fn()
    const { store } = makeStore({ fetchImpl, onFetched: fetched })
    store.want(['/a'])
    await until(() => store.get('/a')?.status === 'ready')
    expect(calls).toEqual([{ url: '/a', range: undefined }, { url: '/a', range: 'bytes=500-', ifRange: '"v1"' }])
    expect(fetched).toHaveBeenCalledWith(expect.objectContaining({ bytes: 1_000, attempts: 2, resumed: true }))
  })

  it('starts over instead of splicing when the file changed between two attempts', async () => {
    let version = 1
    const calls: Call[] = []
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = init?.headers as Record<string, string> | undefined
      calls.push({ url: String(input), range: headers?.Range, ifRange: headers?.['If-Range'] })
      const file = bytes(version === 1 ? 100 : 60, version)
      if (version === 1) {
        version = 2
        let pulls = 0
        const stream = new ReadableStream<Uint8Array>({
          pull(controller) {
            pulls += 1
            if (pulls === 1) controller.enqueue(file.subarray(0, 40))
            else controller.error(new TypeError('connection lost'))
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Length': '100', ETag: '"v1"' } })
      }
      // A re-render replaced the file: If-Range no longer matches, so the whole new file comes back.
      return new Response(file, { status: 200, headers: { 'Content-Length': String(file.length), ETag: '"v2"' } })
    }) as typeof fetch
    const { store } = makeStore({ fetchImpl })
    store.want(['/a'])
    await until(() => store.get('/a')?.status === 'ready')
    expect(calls[1]).toMatchObject({ range: 'bytes=40-', ifRange: '"v1"' })
    expect(calls).toHaveLength(2)
    expect(store.get('/a')).toMatchObject({ loaded: 60, total: 60 })
  })

  it('waits and retries while offline without cache-busting the URL', async () => {
    const { calls, fetchImpl } = server({ '/a': bytes(50) }, ['error', 'error', 'ok'])
    const { store } = makeStore({ fetchImpl })
    store.want(['/a'])
    await until(() => store.get('/a')?.waiting === true)
    await until(() => store.get('/a')?.status === 'ready')
    expect(calls.map((call) => call.url)).toEqual(['/a', '/a', '/a'])
  })

  it('keeps waiting while offline instead of giving up on the clip', async () => {
    let online = false
    const { fetchImpl } = server({ '/a': bytes(10) }, ['error', 'error', 'error', 'error', 'error', 'error'])
    const { store } = makeStore({ fetchImpl, maxEmptyAttempts: 2, isOnline: () => online })
    store.want(['/a'])
    await until(() => (store.get('/a')?.attempts ?? 0) >= 5)
    expect(store.get('/a')?.status).toBe('loading')
    online = true
    store.wake()
    await until(() => store.get('/a')?.status === 'ready')
  })

  it('forgets partial bytes when the preview disappears, so a retry never splices', async () => {
    const file = bytes(1_000, 3)
    const { calls, fetchImpl } = server({ '/a': file }, ['drop-mid', '404', 'ok'])
    const { store } = makeStore({ fetchImpl })
    store.want(['/a'])
    await until(() => store.get('/a')?.status === 'missing')
    store.retry('/a')
    await until(() => store.get('/a')?.status === 'ready')
    expect(calls[2].range).toBeUndefined()
    expect(store.get('/a')).toMatchObject({ loaded: 1_000, total: 1_000 })
  })

  it('never follows a redirect to remote storage: marks the clip for streaming at once', async () => {
    const calls: RequestInit[] = []
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      calls.push(init ?? {})
      // What fetch returns for a redirect with redirect: 'manual'.
      return { type: 'opaqueredirect', status: 0, ok: false, headers: new Headers(), body: null } as unknown as Response
    }) as unknown as typeof fetch
    const { store } = makeStore({ fetchImpl })
    store.want(['/warm', '/next'])
    await until(() => store.get('/warm')?.status === 'remote')
    expect(calls[0].redirect).toBe('manual')
    expect(store.get('/warm')).toMatchObject({ loaded: 0, objectUrl: null, waiting: false })
    // One request, no retries: the queue moves on to the next clip.
    await until(() => calls.length === 2)
    await new Promise((resolve) => setTimeout(resolve, 30))
    expect(fetchImpl).toHaveBeenCalledTimes(2)
  })

  it('never retries a preview the server no longer has', async () => {
    const { calls, fetchImpl } = server({}, ['404'])
    const { store } = makeStore({ fetchImpl })
    store.want(['/gone'])
    await until(() => store.get('/gone')?.status === 'missing')
    await new Promise((resolve) => setTimeout(resolve, 60))
    expect(calls).toHaveLength(1)
  })

  it('gives up after repeated empty attempts while online, and retries on request', async () => {
    const { fetchImpl } = server({ '/a': bytes(10) }, ['error', 'error', 'error'])
    const { store } = makeStore({ fetchImpl, maxEmptyAttempts: 3 })
    store.want(['/a'])
    await until(() => store.get('/a')?.status === 'failed')
    store.retry('/a')
    await until(() => store.get('/a')?.status === 'ready')
  })

  it('lets the most urgent clip preempt a less urgent download and keeps the partial bytes', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => { release = resolve })
    const calls: Call[] = []
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const range = (init?.headers as Record<string, string> | undefined)?.Range
      calls.push({ url, range })
      if (url === '/slow' && !range) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(bytes(40))
            init?.signal?.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')))
          },
        })
        return new Response(stream, { status: 200, headers: { 'Content-Length': '100', ETag: '"s"' } })
      }
      if (url === '/slow') {
        await gate
        return new Response(bytes(60), { status: 206, headers: { 'Content-Range': 'bytes 40-99/100', 'Content-Length': '60' } })
      }
      return new Response(bytes(10), { status: 200, headers: { 'Content-Length': '10' } })
    }) as typeof fetch
    const { store } = makeStore({ fetchImpl })
    store.want(['/slow', '/next'])
    await until(() => store.get('/slow')?.loaded === 40)
    store.want(['/urgent', '/slow'])
    await until(() => store.get('/urgent')?.status === 'ready')
    release()
    await until(() => store.get('/slow')?.status === 'ready')
    expect(calls.map((call) => [call.url, call.range])).toEqual([
      ['/slow', undefined],
      ['/urgent', undefined],
      ['/slow', 'bytes=40-'],
    ])
    expect(store.get('/slow')).toMatchObject({ loaded: 100 })
  })

  it('keeps a few finished clips after they leave the queue and frees the rest', async () => {
    const files = Object.fromEntries(['/1', '/2', '/3', '/4'].map((url) => [url, bytes(5)]))
    const { fetchImpl } = server(files)
    const { store, revoked } = makeStore({ fetchImpl, keepReady: 2 })
    store.want(['/1', '/2', '/3', '/4'])
    await until(() => store.get('/4')?.status === 'ready')
    store.want([])
    expect(store.get('/1')).toBeUndefined()
    expect(store.get('/2')).toBeUndefined()
    expect(store.get('/4')?.status).toBe('ready')
    expect(revoked).toEqual(['blob:test/0', 'blob:test/1'])
  })

  it('holds at most the byte budget: looks ahead less and frees older clips first', async () => {
    const files = { '/a': bytes(400), '/b': bytes(400), '/c': bytes(400), '/d': bytes(400) }
    const { calls, fetchImpl } = server(files)
    const { store, revoked } = makeStore({ fetchImpl, maxBytes: 1_000 })
    store.want(['/a', '/b', '/c'])
    await until(() => store.get('/b')?.status === 'ready')
    await new Promise((resolve) => setTimeout(resolve, 30))
    // Only two 400-byte clips fit in 1000 bytes: the third learns its size from
    // one response, is freed, and waits for room without asking again.
    expect(store.get('/c')).toMatchObject({ status: 'queued', loaded: 0 })
    expect(calls.map((call) => call.url)).toEqual(['/a', '/b', '/c'])

    // Moving on frees the reviewed clip before anything still ahead.
    store.want(['/b', '/c', '/d'])
    await until(() => store.get('/c')?.status === 'ready')
    expect(store.get('/a')).toBeUndefined()
    expect(revoked).toContain('blob:test/0')
    expect(store.get('/d')?.status).toBe('queued')
  })

  it('always loads the current clip, even when it alone exceeds the budget', async () => {
    const { calls, fetchImpl } = server({ '/big': bytes(2_000), '/next': bytes(100) })
    const { store } = makeStore({ fetchImpl, maxBytes: 1_000 })
    store.want(['/big', '/next'])
    await until(() => store.get('/big')?.status === 'ready')
    await new Promise((resolve) => setTimeout(resolve, 30))
    expect(store.get('/next')?.status).toBe('queued')
    store.want(['/next'])
    await until(() => store.get('/next')?.status === 'ready')
    expect(calls.map((call) => call.url)).toEqual(['/big', '/next'])
  })

  it('serves a clip from the persistent cache without touching the network', async () => {
    const { calls, fetchImpl } = server({})
    const cached = new Map<string, Response>([['/a', new Response(new Blob([bytes(30)], { type: 'video/mp4' }))]])
    const cache = {
      match: async (url: RequestInfo | URL) => cached.get(String(url))?.clone(),
      put: async () => {},
      delete: async () => true,
      keys: async () => [],
    } as unknown as Cache
    const { store } = makeStore({ fetchImpl, openCache: async () => cache })
    store.want(['/a'])
    await until(() => store.get('/a')?.status === 'ready')
    expect(calls).toHaveLength(0)
  })
})
