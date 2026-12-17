// Compare built frontends with an initially absent preview and a stalled
// session recording. Only synthetic bytes. No live server, account or network.
import { execFileSync } from 'node:child_process'
import { join } from 'node:path'
import { webkit, devices } from 'playwright'

const mp4 = execFileSync('ffmpeg', ['-loglevel', 'error', '-f', 'lavfi', '-i',
  'testsrc2=s=960x540:r=60:d=5', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '28',
  '-maxrate', '1200k', '-bufsize', '2400k', '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', '-'])
const publishMs = Number(process.env.PUBLISH_MS ?? 500)
const browser = await webkit.launch()
async function measure(dist) {
  const page = await browser.newPage({ ...devices['iPhone 13'], locale: 'fr-FR', serviceWorkers: 'block' })
  const items = [1, 2, 3].map(id => ({
    id, session_id: 1, session_video_id: 1, triage_status: 'pending', start_s: 0, end_s: 5,
    detection_s: 2, effective_start_s: 0, effective_end_s: 5, duration_s: 5,
    video_play_url: '/api/v1/session-videos/1/play', video_duration_seconds: 300, modifiers: [],
  }))
  const previews = items.map(({ id }) => ({
    id, preview_url: '/api/v1/clip-triage/candidates/' + id + '/preview', preview_start_s: 0, preview_end_s: 5,
  }))
  let publishedAt
  let fetched = 0
  page.on('pageerror', err => console.error(err.message))
  await page.route('https://triage.test/**', route => {
    const { pathname, searchParams } = new URL(route.request().url())
    if (process.env.DEBUG_LAB && !pathname.startsWith('/assets/')) console.log(pathname)
    const json = data => route.fulfill({ json: data })
    if (pathname === '/triage') return route.fulfill({ path: join(dist, 'index.html') })
    if (pathname.startsWith('/assets/')) return route.fulfill({ path: join(dist, pathname) })
    if (pathname.endsWith('/bootstrap')) return json({ me: { user_id: 1, email: 'test@example.test', role: 'owner', divers: [], features: { shared_sessions: true } } })
    if (pathname.endsWith('/summary')) return json({ can_manage: true, pending_count: 3, incomplete_count: 0, sessions: [] })
    if (pathname.endsWith('/candidates')) {
      publishedAt = Date.now() + publishMs
      return json({ items, total: items.length, divers: [], rotation: [], has_more: false })
    }
    const ready = Date.now() >= publishedAt
    if (pathname.endsWith('/previews')) return json(ready ? previews.filter(p => searchParams.getAll('ids').includes(String(p.id))) : [])
    const match = pathname.match(/\/candidates\/(\d+)$/)
    if (match) {
      const index = Number(match[1]) - 1
      if (route.request().method() === 'PATCH') return json({ ...items[index], skipped_at: new Date().toISOString() })
      return json(ready ? { ...items[index], ...previews[index] } : items[index])
    }
    if (pathname.endsWith('/preview') && ready) {
      fetched++
      return route.fulfill({ contentType: 'video/mp4', body: mp4 })
    }
    if (pathname.endsWith('/play')) return // original never answers
    return json({ items: [], total: 0, remaining: 0 })
  })
  await page.addInitScript(() => {
    let previous, active, shown
    window.waits = []
    const sample = () => {
      const id = document.querySelector('[data-clip-id]')?.dataset.clipId
      if (id !== active) {
        active = id
        previous = undefined
        shown = performance.now()
      }
      const v = document.querySelector('video:not([aria-hidden="true"])')
      if (active && !window.waits[active - 1] && v && v.readyState >= 2 && !v.seeking && !v.paused
        && v.currentTime > previous && v.currentTime - previous < 0.1) {
        window.waits[active - 1] = Math.round(performance.now() - shown)
      }
      previous = v?.currentTime
      requestAnimationFrame(sample)
    }
    requestAnimationFrame(sample)
  })
  try {
    await page.goto('https://triage.test/triage', { waitUntil: 'domcontentloaded' })
    for (let i = 0; i < items.length; i++) {
      await page.waitForFunction(index => window.waits[index] > 0, i, { timeout: 16_000 })
      if (i < items.length - 1) {
        await page.waitForTimeout(1000)
        await page.getByRole('button', { name: 'Ignorer', exact: true }).tap({ timeout: 3000 })
      }
    }
    console.log(JSON.stringify({ dist, publishMs, moving_ms: await page.evaluate(() => window.waits), fetched }))
  } finally {
    await page.close()
  }
}
try {
  for (const dist of process.argv.slice(2)) await measure(dist)
} finally {
  await browser.close()
}
