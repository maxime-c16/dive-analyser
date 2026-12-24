import { test, expect, type Page } from '@playwright/test'
import fs from 'node:fs'
import http from 'node:http'
import { PAGE, playbackReady, poll } from '../fixtures/playbackStart'
let mediaServer: http.Server
let mediaBase = ''
// Only the warmed-proxy measurement test slows the proxy down (ms per file).
let proxyPaceMs = 0
// How long storage takes to grant an original or HQ file.
const GRANT_MS = 1000
// While a spec times the first picture, a grant takes so long that a player
// waiting for one cannot pass, even though GitHub's slowest Macs need twice the
// time of a normal one: the limits stay well under it.
const SLOW_GRANT_MS = 4000
let grantMs = GRANT_MS
// Storage that lets the page read files (B2 with CORS): the viewer keeps the
// next clips on the phone. Off by default, as storage answers today.
let storageCors = false

// Media from e2e/fixtures/playbackMedia.ts: a 720p proxy and a 1080p HQ
// file, the latter served as the clip's durable HQ derivative (and its
// original). The player keeps one element, so sound follows the element on
// screen.
const previewPath = process.env.PLAYBACK_PREVIEW_FILE!
const originalPath = process.env.PLAYBACK_ORIGINAL_FILE!
test.beforeAll(async ({ browser, baseURL }) => {
  test.setTimeout(90_000)
  await playbackReady(browser, baseURL)
  mediaServer = http.createServer((request, response) => {
    if (storageCors) response.setHeader('Access-Control-Allow-Origin', '*')
    if (request.url?.includes('/media/revisions/')) {
      setTimeout(() => { response.writeHead(302, { Location: '/original.mov', 'Cache-Control': 'private, no-store' }); response.end() }, grantMs)
      return
    }
    const bytes = fs.readFileSync(request.url === '/original.mov' ? originalPath : previewPath)
    const range = request.headers.range?.match(/bytes=(\d+)-(\d*)/)
    const start = range ? Number(range[1]) : 0
    const end = range?.[2] ? Math.min(Number(range[2]), bytes.length - 1) : bytes.length - 1
    response.writeHead(range ? 206 : 200, { 'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes',
      'Content-Length': end - start + 1, 'Cache-Control': 'private, max-age=3600',
      ...(range ? { 'Content-Range': `bytes ${start}-${end}/${bytes.length}` } : {}) })
    const body = bytes.subarray(start, end + 1)
    if (!proxyPaceMs || !request.url?.includes('/media/cache/')) return response.end(body)
    // Spread the proxy file over proxyPaceMs of wall time. The schedule follows
    // the clock, so a busy host can only make the download slower.
    const perMs = bytes.length / proxyPaceMs
    const began = performance.now()
    let offset = 0
    const send = () => {
      if (response.destroyed) return
      const due = Math.min(body.length, Math.ceil((performance.now() - began) * perMs))
      if (due > offset) response.write(body.subarray(offset, offset = due))
      if (offset >= body.length) return response.end()
      setTimeout(send, 5)
    }
    send()
  })
  await new Promise<void>(resolve => mediaServer.listen(0, '127.0.0.1', resolve))
  mediaBase = `http://127.0.0.1:${(mediaServer.address() as { port: number }).port}`
})
test.afterAll(async () => { mediaServer?.closeAllConnections(); await new Promise<void>(resolve => mediaServer.close(() => resolve())) })
// A 720p proxy (the preview Auto may climb from to HQ; a 360p proxy counts
// too little to ever justify HQ) and a ready HQ derivative behind the same
// delayed redirect, as the status API reports them.
const status = (uuid: string) => ({
  video_uuid: uuid, status: 'ready', can_request: false, available_renditions: ['proxy_720p'],
  playback_url: `${mediaBase}/api/v1/media/revisions/${uuid}/play`,
  cache_entries: [{ rendition: 'proxy_720p', playback_url: `${mediaBase}/api/v1/media/cache/${uuid}/play` }],
  derivatives: {
    transform_version: 'ffmpeg-h264-web-v2',
    hq: { state: 'ready', playback_url: `${mediaBase}/api/v1/media/revisions/${uuid}-hq/play` },
    light: { state: 'missing' }, poster: { state: 'missing' },
  },
})
test.beforeEach(async ({ page }) => {
  proxyPaceMs = 0
  storageCors = false
  grantMs = GRANT_MS
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    const pathname = url.pathname
    if (pathname === '/api/v1/auth/me') return route.fulfill({ json: { user_id: 1, email: 'fixture@example.test', role: 'owner', divers: [] } })
    if (pathname.endsWith('/media/status/batch')) {
      const { video_uuids } = route.request().postDataJSON()
      return route.fulfill({ json: Object.fromEntries(video_uuids.map((uuid: string) => [uuid, status(uuid)])) })
    }
    if (pathname.endsWith('/status')) return route.fulfill({ json: status(pathname.split('/').at(-2)!) })
    if (url.origin === mediaBase) return route.continue()
    return route.fulfill({ json: { liked: false, like_count: 0, comment_count: 0, items: [], active_count: 0 } })
  })
  await page.goto(PAGE)
})
// Reads (or calls) an export of the playback policy module instance the player
// itself uses, which the fixture page publishes: its state is the player's.
const policy = (page: Page, name: string, ...args: unknown[]) => page.evaluate(({ name, args }) => {
  const module = (window as any).__playbackPolicy
  if (!(name in module)) throw new Error(`playbackPolicy has no ${name}`)
  return typeof module[name] === 'function' ? module[name](...args) : module[name]
}, { name, args })
// An explicit network input: one prior 60 Mbps sample, as an earlier good
// download would leave. Loopback transfers are too fast to count (and WebKit
// reports no media resource timing); the player's Auto still decides HQ.
const recordGoodNetwork = async (page: Page) => {
  await policy(page, 'recordThroughput', 60)
  expect(await policy(page, 'throughputEstimate')).toBe(60)
}
const visibleVideo = '[role=dialog] video:not([aria-hidden])'
const playingWithAudio = (page: Page) => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) =>
  !v.muted && v.volume > 0 && !v.paused && v.currentTime > 0.15 &&
  (v as HTMLVideoElement & { audioTracks: { enabled: boolean }[] }).audioTracks[0]?.enabled)
// Times in the page, from the gesture's own event (capture phase) to the first
// presented frame of a new visible video whose currentTime exceeds minTime
// (-1: any frame), so Playwright polling and runner overhead are excluded.
const armFrameTimer = (page: Page, events: string[], minTime: number) => page.evaluate(({ events, minTime, selector }) => {
  const previous = document.querySelector(selector)
  const state = { start: 0, frame: 0 }
  ;(window as any).__frameTimer = state
  const listeners = new AbortController()
  const watched = new WeakSet<HTMLVideoElement>()
  const begin = () => {
    listeners.abort()
    state.start = performance.now()
    const scan = () => {
      if (state.frame || performance.now() - state.start > 10_000) return
      const video = document.querySelector<HTMLVideoElement>(selector)
      if (video && video !== previous && !watched.has(video)) {
        watched.add(video)
        const onFrame = () => {
          if (state.frame) return
          if (video.currentTime > minTime && document.querySelector(selector) === video) state.frame = performance.now() - state.start
          else video.requestVideoFrameCallback(onFrame)
        }
        video.requestVideoFrameCallback(onFrame)
      }
      requestAnimationFrame(scan)
    }
    scan()
  }
  for (const type of events) document.addEventListener(type, begin, { capture: true, signal: listeners.signal })
}, { events, minTime, selector: visibleVideo })
const measuredFrame = async (page: Page) => {
  await poll(() => page.evaluate(() => (window as any).__frameTimer.frame)).toBeGreaterThan(0)
  return page.evaluate(() => (window as any).__frameTimer.frame as number)
}
// Desktop clicks the arrow; the mobile layout drags the feed itself.
const navigate = async (page: Page, mobile: boolean | undefined, direction: 'Next' | 'Previous') => {
  if (!mobile) {
    await page.getByRole('button', { name: direction, exact: true }).click()
    return
  }
  const box = await page.locator('.clip-gesture').boundingBox()
  expect(box).not.toBeNull()
  const x = box!.x + box!.width / 2
  const from = box!.y + box!.height * (direction === 'Next' ? 0.7 : 0.3)
  const to = box!.y + box!.height * (direction === 'Next' ? 0.3 : 0.7)
  await page.mouse.move(x, from)
  await page.mouse.down()
  await page.mouse.move(x, to, { steps: 6 })
  await page.mouse.up()
}
// Phones get the Reels layout: tap the video to pause, and speed and quality
// live in More options › Playback.
const isReels = async (page: Page) => (await page.locator('.clip-viewer.is-reels').count()) > 0
async function openPlaybackSheet(page: Page) {
  await page.getByRole('button', { name: 'More options' }).click()
  await page.getByRole('dialog', { name: 'More options' }).getByRole('button', { name: 'Playback', exact: true }).click()
}
async function closeSheet(page: Page) {
  await page.keyboard.press('Escape')
  await expect(page.locator('.reels-more-sheet')).toHaveCount(0)
}
async function expectQuality(page: Page, label: string) {
  const reels = await isReels(page)
  if (reels) await openPlaybackSheet(page)
  await expect(page.getByRole('button', { name: 'Change video quality' })).toContainText(label)
  if (reels) await closeSheet(page)
}
test('starts from the prepared preview, upgrades HQ and keeps sound continuous', async ({ page }) => {
  await recordGoodNetwork(page)
  await page.getByRole('button', { name: 'Open dive' }).focus()
  await page.waitForTimeout(700)
  await armFrameTimer(page, ['click'], 0.15)
  grantMs = SLOW_GRANT_MS
  await page.getByRole('button', { name: 'Open dive' }).click()
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.15)
  expect(await measuredFrame(page)).toBeLessThan(2500)
  grantMs = GRANT_MS
  await poll(() => playingWithAudio(page)).toBe(true)
  // Auto climbs from the prepared proxy to HQ at a natural boundary.
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.videoWidth)).toBe(1080)
  // Check before opening the quality sheet, which itself counts as a gesture.
  await poll(() => playingWithAudio(page)).toBe(true)
  await expectQuality(page, 'HQ')
  await page.evaluate(() => {
    const video = document.querySelector<HTMLVideoElement>('[role=dialog] video:not([aria-hidden])')!
    ;(window as any).__seeks = []
    video.addEventListener('seeking', () => (window as any).__seeks.push(video.currentTime))
  })
  await page.waitForTimeout(3000)
  const seekPositions = await page.evaluate(() => (window as any).__seeks as number[])
  expect(seekPositions.filter(time => time > 0.1)).toHaveLength(0)
  const reels = await isReels(page)
  await (reels ? page.locator('.clip-gesture') : page.getByRole('button', { name: 'Pause video', exact: true }).last()).click()
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.paused)).toBe(true)
  // Pausing may swap the source, which rebuilds the controls: a second tap
  // within that quarter of a second is lost.
  await page.waitForTimeout(500)
  await (reels ? page.locator('.clip-gesture') : page.getByRole('button', { name: 'Play video', exact: true }).last()).click()
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.paused)).toBe(false)
  if (reels) {
    await openPlaybackSheet(page)
    await page.getByRole('group', { name: 'Playback speed' }).getByRole('button', { name: /^0[.,]5/ }).click()
    await closeSheet(page)
  } else {
    await page.getByRole('combobox', { name: 'Playback speed' }).selectOption('0.5')
  }
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.playbackRate)).toBe(0.5)
  // Reels shows the speaker only while paused (Instagram puts it above ▶).
  if (reels) await page.locator('.clip-gesture').click()
  await page.getByRole('button', { name: 'Mute video', exact: true }).click()
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.muted)).toBe(true)
  await expect(page.locator('[role=dialog] video')).toHaveCount(1)
})
test('prepared next and previous dives start without waiting for the original redirect', async ({ page }, info) => {
  const mobile = info.project.use.isMobile
  await recordGoodNetwork(page)
  await page.getByRole('button', { name: 'Open dive' }).click()
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.2)
  await page.waitForTimeout(1000)
  grantMs = SLOW_GRANT_MS
  for (const direction of ['Next', 'Previous'] as const) {
    await armFrameTimer(page, [mobile ? 'pointerup' : 'click'], -1)
    await navigate(page, mobile, direction)
    await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.15)
    expect(await measuredFrame(page)).toBeLessThan(2000)
    await poll(() => playingWithAudio(page)).toBe(true)
    await expect(page.getByTestId('clip-cover')).toHaveCount(0)
  }
})

test('with storage open to the page, the next dives play from the phone at once', async ({ page }, info) => {
  storageCors = true
  const mobile = info.project.use.isMobile
  await recordGoodNetwork(page)
  await page.getByRole('button', { name: 'Open dive' }).click()
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.2)
  // Let the next clips arrive whole (each grant takes a second).
  await page.waitForTimeout(4000)
  grantMs = SLOW_GRANT_MS
  for (const direction of ['Next', 'Next', 'Previous'] as const) {
    await armFrameTimer(page, [mobile ? 'pointerup' : 'click'], -1)
    await navigate(page, mobile, direction)
    expect(await measuredFrame(page)).toBeLessThan(2000)
    await expect(page.locator(visibleVideo)).toHaveAttribute('src', /^blob:/)
    await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.15)
    await expect(page.getByTestId('clip-cover')).toHaveCount(0)
  }
  await expect(page.locator('[role=dialog] video')).toHaveCount(1)
})

test('returning to a loaded dive keeps the same HQ element playing', async ({ page }, info) => {
  // With a good prior network sample, Auto reaches HQ first.
  await recordGoodNetwork(page)
  await page.getByRole('button', { name: 'Open dive' }).focus()
  await page.waitForTimeout(700)
  await page.getByRole('button', { name: 'Open dive' }).click()
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.videoWidth)).toBe(1080)
  await page.evaluate(() => { (window as any).__loadedHQ = document.querySelector('[role=dialog] video:not([aria-hidden])') })
  await navigate(page, info.project.use.isMobile, 'Next')
  await expect(page.locator(visibleVideo)).toHaveAttribute('src', /playback-2/)
  await poll(() => page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.15)
  await navigate(page, info.project.use.isMobile, 'Previous')
  await expect(page.locator(visibleVideo)).toHaveAttribute('src', /playback-1/)
  // The retained HQ element returns as is: no preview reload, no second climb.
  const returned = await page.locator(visibleVideo).evaluate((v: HTMLVideoElement) => ({ same: v === (window as any).__loadedHQ, width: v.videoWidth }))
  expect(returned).toEqual({ same: true, width: 1080 })
  await poll(() => page.evaluate(() => {
    const video = document.querySelector<HTMLVideoElement>('[role=dialog] video:not([aria-hidden])')!
    return video === (window as any).__loadedHQ && !video.paused && video.videoWidth === 1080
  })).toBe(true)
  await expectQuality(page, 'HQ')
  await expect(page.locator('[role=dialog] video')).toHaveCount(1)
})

test('a warmed proxy download records a network sample', async ({ page }) => {
  // Each proxy response takes at least 2 s: far past the 0.3 s cache-hit
  // cutoff on any host, and under the 4 s partial-sample fallback normally.
  proxyPaceMs = 2000
  expect(await policy(page, 'throughputEstimate')).toBeNull()
  // Focus only warms the clip (no viewer, so no other speed source).
  await page.getByRole('button', { name: 'Open dive' }).focus()
  await poll(() => policy(page, 'throughputEstimate'), { timeout: 20_000 }).not.toBeNull()
  // Buffered media seconds per wall second × the 720p proxy's 1.1 Mbps: about
  // 5 s over at least 2 s counts no more than ~3 Mbps, short of HQ's headroom.
  const estimate = await policy(page, 'throughputEstimate') as number
  expect(estimate).toBeGreaterThan(0)
  expect(estimate).toBeLessThan(await policy(page, 'HQ_REQUIRED_MBPS') as number)
})

test('one tap restores blocked sound and keeps it through repeated clip changes', async ({ page }, info) => {
  // Playwright ordinarily allows autoplay. Enforce a per-element sound grant
  // while keeping real WebKit playback, touch events and media loading.
  await page.evaluate(() => {
    const media = HTMLMediaElement.prototype
    const play = media.play
    const unlocked = new WeakSet<HTMLMediaElement>()
    Object.defineProperty(media, 'autoplay', { configurable: true, get: () => false, set: () => {} })
    media.play = function () {
      if (!this.muted && !unlocked.has(this)) return Promise.reject(new DOMException('Gesture required', 'NotAllowedError'))
      return play.call(this)
    }
    document.addEventListener('volumechange', event => {
      const video = event.target
      if (video instanceof HTMLVideoElement && !video.muted && !video.paused && video.played.length) unlocked.add(video)
    }, true)
  })
  const mobile = info.project.use.isMobile
  const video = page.locator(visibleVideo)
  await page.getByRole('button', { name: 'Open dive' }).click()
  await poll(() => video.evaluate((v: HTMLVideoElement) => v.muted && !v.paused && v.currentTime > 0.3)).toBe(true)
  const surface = page.locator('.clip-gesture')
  if (mobile) await surface.tap()
  else await surface.click()
  // Include the single-tap delay. A pause here would mask the original issue.
  await page.waitForTimeout(500)
  expect(await playingWithAudio(page)).toBe(true)
  let previous = 1
  for (const id of [2, 3, 4, 3, 2, 1]) {
    await navigate(page, mobile, id > previous ? 'Next' : 'Previous')
    previous = id
    await expect(video).toHaveAttribute('src', new RegExp('playback-' + id))
    await poll(() => playingWithAudio(page), { timeout: 5000 }).toBe(true)
  }
})
