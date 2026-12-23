import { expect, type Browser } from '@playwright/test'

/** The fixture page, which mounts the real player. */
export const PAGE = '/e2e/fixtures/playback-regression.html'

/**
 * `expect.poll` that looks often. Playwright's default backs off to once a
 * second, which adds up over the dozens of player states these specs wait for.
 */
export const poll = <T>(read: () => T | Promise<T>, options: { timeout?: number } = {}) =>
  expect.poll(read, { intervals: [100], ...options })

/**
 * Ready to measure: ci/gate.sh gets and serves the page while Playwright and
 * WebKit start, and a clip has played once with sound. On a fresh machine the
 * first one starts late, whichever spec it falls on, and the specs time what a
 * viewer waits for.
 */
export const playbackReady = (browser: Browser, baseURL: string | undefined) => (ready ??= prepare(browser, baseURL))

// Once per worker: with several workers Playwright runs beforeAll for every spec.
let ready: Promise<void> | undefined

async function prepare(browser: Browser, baseURL: string | undefined) {
  const served = expect.poll(() => fetch(baseURL + PAGE).then(response => response.ok, () => false),
    { intervals: [100], timeout: 60_000 }).toBe(true)
  const page = await browser.newPage()
  await page.goto(`file://${process.env.PLAYBACK_PREVIEW_FILE}`)
  await page.waitForFunction(() => {
    const video = document.querySelector('video')!
    if (video.paused) void video.play()
    return !video.muted && video.currentTime > 0.2
  }, undefined, { polling: 100 })
  await page.close()
  await served
}
