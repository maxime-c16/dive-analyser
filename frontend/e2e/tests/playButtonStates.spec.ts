import { test, expect } from '@playwright/test'
import fs from 'node:fs'
import http from 'node:http'
import { pageServed, poll } from '../fixtures/poll'

// #267: on a link that stalls mid-clip, the clip viewer shows a wait ring
// (never ⏸ on a frozen frame, never ▶ unless a tap plays), and tapping during
// the wait never makes the player fetch a new URL. Same media as
// progressivePlayback.spec.ts (e2e/fixtures/playbackMedia.ts).
const previewPath = process.env.PLAYBACK_PREVIEW_FILE!
let mediaServer: http.Server
let mediaBase = ''
let released = false
let held: Array<() => void> = []
const mediaUrls: string[] = []
const mediaRequests: Array<{ url: string; range: string }> = []
const openResponses = new Set<http.ServerResponse>()

const PAGE = '/e2e/fixtures/playback-regression.html'
// Asking for the browser starts it now, not in the first test.
test.beforeAll(async ({ browser: _browser, baseURL }) => {
  test.setTimeout(90_000)
  await pageServed(baseURL + PAGE)
  const bytes = fs.readFileSync(previewPath)
  // The link streams the first half of the clip at about 3× its bitrate (so
  // WebKit starts playing), then holds every later byte until the test
  // releases the connection: playback catches up and freezes mid-clip.
  const cutoff = Math.floor(bytes.length / 2)
  const CHUNK = 64 * 1024
  mediaServer = http.createServer((request, response) => {
    mediaUrls.push(request.url ?? '')
    mediaRequests.push({ url: request.url ?? '', range: request.headers.range ?? '' })
    openResponses.add(response)
    response.on('close', () => openResponses.delete(response))
    if (request.url?.includes('/media/revisions/')) {
      // The original never arrives: the player must stay on the preview.
      held.push(() => response.destroy())
      return
    }
    const range = request.headers.range?.match(/bytes=(\d+)-(\d*)/)
    const start = range ? Number(range[1]) : 0
    const end = range?.[2] ? Math.min(Number(range[2]), bytes.length - 1) : bytes.length - 1
    response.writeHead(range ? 206 : 200, { 'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes',
      'Content-Length': end - start + 1, 'Cache-Control': 'private, max-age=3600',
      ...(range ? { 'Content-Range': `bytes ${start}-${end}/${bytes.length}` } : {}) })
    let at = start
    const pump = () => {
      if (response.destroyed) return
      if (at > end) { response.end(); return }
      if (at >= cutoff && !released) { held.push(pump); return }
      const next = Math.min(end + 1, at + CHUNK, at < cutoff ? cutoff : Infinity)
      response.write(bytes.subarray(at, next))
      at = next
      setTimeout(pump, released ? 0 : 100)
    }
    pump()
  })
  await new Promise<void>(resolve => mediaServer.listen(0, '127.0.0.1', resolve))
  mediaBase = `http://127.0.0.1:${(mediaServer.address() as { port: number }).port}`
})
test.afterEach(() => { held = []; openResponses.forEach(response => response.destroy()); openResponses.clear() })
test.afterAll(async () => { mediaServer.closeAllConnections(); await new Promise<void>(resolve => mediaServer.close(() => resolve())) })

const status = (uuid: string) => ({
  video_uuid: uuid, status: 'ready', can_request: false, available_renditions: ['proxy_360p'],
  playback_url: `${mediaBase}/api/v1/media/revisions/${uuid}/play`,
  cache_entries: [{ rendition: 'proxy_360p', playback_url: `${mediaBase}/api/v1/media/cache/${uuid}/play` }],
})

test.beforeEach(async ({ page }) => {
  released = false
  held = []
  mediaUrls.length = 0
  mediaRequests.length = 0
  // Count every source reload the page makes, whatever URL it uses.
  await page.addInitScript(() => {
    const load = HTMLMediaElement.prototype.load
    ;(window as any).__mediaLoads = 0
    HTMLMediaElement.prototype.load = function (this: HTMLMediaElement) { (window as any).__mediaLoads += 1; return load.call(this) }
  })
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

const visibleVideo = '[role=dialog] video:not([aria-hidden])'

test('a mid-clip stall shows a wait ring, and taps never refetch', async ({ page }) => {
  await page.getByRole('button', { name: 'Open dive' }).click()
  const video = page.locator(visibleVideo)
  await poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0.3)
  const ring = page.getByRole('status', { name: 'Loading…' })
  const playIndicator = page.locator('.clip-play-indicator')
  const transport = page.locator('.clip-transport button').first()
  // The tap a viewer makes on a phone: the video surface (the HUD may be hidden).
  const surface = page.locator('.clip-gesture')

  // Playback reaches the held bytes: the frame freezes while the element is not paused.
  await expect(ring).toBeVisible({ timeout: 20_000 })
  expect(await video.evaluate((v: HTMLVideoElement) => v.paused)).toBe(false)
  await expect(playIndicator).toHaveCount(0)
  await expect(transport.locator('.lucide-pause')).toHaveCount(0)
  const src = await video.evaluate((v: HTMLVideoElement) => v.currentSrc)
  const requestsBefore = mediaRequests.length
  const loadsBefore = await page.evaluate(() => (window as any).__mediaLoads as number)

  // Tap during the wait: it pauses, and ▶ now tells the truth.
  await surface.click()
  await poll(() => video.evaluate((v: HTMLVideoElement) => v.paused)).toBe(true)
  await expect(ring).toHaveCount(0)
  await expect(playIndicator).toBeVisible()
  // Tap ▶: it asks to play again, and waits honestly for the same bytes.
  await surface.click()
  await poll(() => video.evaluate((v: HTMLVideoElement) => v.paused)).toBe(false)
  await expect(ring).toBeVisible()
  await expect(playIndicator).toHaveCount(0)
  expect(await video.evaluate((v: HTMLVideoElement) => v.currentSrc)).toBe(src)
  // No new request at all, not even the same URL again, and no load().
  expect(mediaRequests.slice(requestsBefore)).toEqual([])
  expect(await page.evaluate(() => (window as any).__mediaLoads as number)).toBe(loadsBefore)

  // The link comes back: the ring goes away and ⏸ returns while time moves.
  released = true
  held.splice(0).forEach(resume => resume())
  const resumedAt = await video.evaluate((v: HTMLVideoElement) => v.currentTime)
  await poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime), { timeout: 20_000 }).toBeGreaterThan(resumedAt + 0.5)
  await expect(ring).toHaveCount(0)
  await expect(playIndicator).toHaveCount(0)
  // Reels has no pause button (a tap pauses, as on Instagram); elsewhere ⏸ returns.
  if (!(await page.locator('.clip-viewer.is-reels').count())) await expect(transport.locator('.lucide-pause')).toHaveCount(1)
  expect(await video.evaluate((v: HTMLVideoElement) => v.currentSrc)).toBe(src)
})
