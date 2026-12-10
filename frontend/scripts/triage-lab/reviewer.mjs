#!/usr/bin/env node
// Scripted reviewer for the triage lab. Drives the mobile details tab in
// WebKit (the Safari engine) like a person on a phone: watch each dive until
// about two seconds of it have actually played, fill code/apparatus/rating,
// publish, repeat. When the clip does not move it does what a person does:
// tap play, then tap retry. Everything is timed from inside the page.
//
//   node scripts/triage-lab/reviewer.mjs --base http://localhost:4800 --profile metro --seed 7 --minutes 10 --out run.json
import { webkit, devices } from 'playwright'
import fs from 'node:fs'

const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, index, all) => {
  if (value.startsWith('--')) pairs.push([value.slice(2), all[index + 1]])
  return pairs
}, []))
const BASE = args.base ?? 'http://localhost:4800'
const PROFILE = args.profile ?? 'metro'
const SEED = Number(args.seed ?? 7)
const MINUTES = Number(args.minutes ?? 10)
const MAX_CLIPS = Number(args.clips ?? 55)
const WATCH_S = 2.0 // media seconds a reviewer needs to see before deciding
const NUDGE_AFTER_MS = 5_000 // a person taps something after ~5 s of a frozen clip
const GIVE_UP_MS = 60_000 // decide without seeing the dive after a minute
const THINK_MS = 1_200 // same fixed form-filling time for every build
const RELOAD_AFTER_MS = 60_000 // a stuck reviewer reloads the page after a minute

const monitor = () => {
  const lab = { clip: null, shownAt: 0, played: 0, firstFrameAt: null, lastAdvanceAt: null, freezes: 0, frozen: false, lastTime: null, alerts: 0, alertText: null }
  const visible = (el) => Boolean(el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
  setInterval(() => {
    const now = performance.now()
    const stage = document.querySelector('[data-clip-id]')
    const clip = stage?.getAttribute('data-clip-id') ?? null
    if (clip !== lab.clip) {
      Object.assign(lab, { clip, shownAt: now, played: 0, firstFrameAt: null, lastAdvanceAt: null, frozen: false, lastTime: null })
    }
    const video = [...document.querySelectorAll('video')].find((el) => !el.classList.contains('triage-video-standby') && el.getAttribute('aria-hidden') !== 'true')
    if (video) {
      const t = video.currentTime
      if (lab.lastTime != null && video.readyState >= 2 && !video.seeking) {
        const delta = t - lab.lastTime
        if (delta > 0 && delta < 0.5) {
          lab.played += delta
          lab.firstFrameAt ??= now
          lab.lastAdvanceAt = now
          lab.frozen = false
        }
      }
      lab.lastTime = t
    }
    if (lab.firstFrameAt != null && !lab.frozen && lab.played < 2.0 && now - lab.lastAdvanceAt > 1000) {
      lab.frozen = true
      lab.freezes += 1
    }
    const alert = [...document.querySelectorAll('.triage-mobile-stage [role="alert"]')].find(visible)
    const text = alert?.textContent ?? null
    if (text && text !== lab.alertText) lab.alerts += 1
    lab.alertText = text
  }, 50)
  window.__lab = lab
  window.__labVisible = visible
}

const readLab = (page) => page.evaluate(() => {
  const lab = window.__lab
  const visible = window.__labVisible
  return {
    ...lab,
    now: performance.now(),
    play: visible(document.querySelector('.triage-mobile-play-indicator')),
    retry: visible(document.querySelector('.triage-unplayable button')),
    keep: (() => {
      const button = document.querySelector('.triage-mobile-btn-keep')
      return Boolean(button && !button.disabled)
    })(),
  }
})

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const post = (path, body) => fetch(BASE + path, { method: 'POST', body: JSON.stringify(body) })

await post('/lab/start', { profile: 'wifi', seed: SEED, scenario: 'incomplete' })
const browser = await webkit.launch()
const context = await browser.newContext({ ...devices['iPhone 13'], locale: 'fr-FR' })
await context.addInitScript(monitor)
const page = await context.newPage()
if (args.trace) {
  // Debug aid: every write and every clip switch, timed from the start.
  const t0 = Date.now()
  const at = () => ((Date.now() - t0) / 1000).toFixed(1)
  page.on('request', (request) => {
    if (request.method() === 'PATCH') console.log(at(), 'PATCH', request.url().split('/candidates/')[1], request.postData())
  })
  page.on('response', (response) => {
    if (response.request().method() === 'PATCH') console.log(at(), 'PATCH done', response.status(), response.url().split('/candidates/')[1])
  })
  setInterval(async () => {
    const clip = await page.evaluate(() => window.__lab?.clip).catch(() => null)
    if (clip !== page.__lastClip) console.log(at(), 'clip ->', clip)
    page.__lastClip = clip
  }, 100)
}
await page.goto(`${BASE}/triage?tab=incomplete&order=chronological`)
await page.waitForSelector('[data-clip-id]', { timeout: 60_000 })
await post('/lab/link', { profile: PROFILE, seed: SEED })
const startedAt = Date.now()

const clips = []
let previous = null
let publishAt = null
let publishWall = null
// Clips the page replaced before the reviewer acted on them. A person notices
// and carries on with the clip now on screen, so we do the same (once each).
let switched = 0
const replaced = async (clip) => {
  switched += 1
  previous = clip.clip
  publishAt = null
  process.stdout.write(`clip ${clip.clip} replaced on screen before any decision\n`)
}
while (clips.length < MAX_CLIPS && Date.now() - startedAt < MINUTES * 60_000) {
  // 1. Wait for the next clip to appear.
  let lab = await readLab(page)
  let waitStart = Date.now()
  let lastSubmit = Date.now()
  let reloads = 0
  while (lab.clip === previous || lab.clip == null) {
    if (Date.now() - waitStart > RELOAD_AFTER_MS) {
      // Stuck for a minute: reload the page, as the reviewer did in prod. Twice, then give up.
      if (reloads >= 2) break
      reloads += 1
      if (clips.length) clips[clips.length - 1].reloads = reloads
      await page.reload().catch(() => {})
      await page.waitForSelector('[data-clip-id]', { timeout: 120_000 }).catch(() => {})
      waitStart = Date.now()
    }
    // A save that failed leaves the clip on screen with an error: publish again, like a person.
    if (previous != null && lab.clip === previous && lab.keep && Date.now() - lastSubmit > 8_000) {
      await page.click('.triage-mobile-btn-keep', { timeout: 2_000 }).catch(() => {})
      clips[clips.length - 1].resubmits = (clips[clips.length - 1].resubmits ?? 0) + 1
      lastSubmit = Date.now()
    }
    await sleep(50)
    lab = await readLab(page)
  }
  if (lab.clip === previous || lab.clip == null) {
    clips.push({ clip: previous, stuck: true })
    break
  }
  // After a reload the page clock restarts: count the whole stuck time on the wall clock.
  const blocked = publishAt == null ? 0 : reloads ? Date.now() - publishWall : Math.max(0, lab.shownAt - publishAt)
  const clip = { clip: lab.clip, blocked_ms: blocked, taps: 0, freezes0: lab.freezes, alerts0: lab.alerts }
  const shownAt = lab.shownAt
  let lastNudge = shownAt
  // 2. Watch until enough of the dive played, nudging like a person would.
  while ((lab.clip === clip.clip || lab.clip == null) && lab.played < WATCH_S && lab.now - shownAt < GIVE_UP_MS) {
    const quietSince = Math.max(lastNudge, lab.lastAdvanceAt ?? shownAt)
    if (lab.now - quietSince > NUDGE_AFTER_MS) {
      const target = lab.retry ? '.triage-unplayable button' : lab.play ? '.triage-mobile-play-indicator' : null
      if (target) {
        await page.click(target, { timeout: 2_000 }).catch(() => {})
        clip.taps += 1
      }
      lastNudge = lab.now
    }
    await sleep(100)
    lab = await readLab(page)
  }
  if (lab.clip !== clip.clip) {
    await replaced(clip)
    continue
  }
  clip.wait_ms = lab.firstFrameAt != null ? lab.firstFrameAt - shownAt : lab.now - shownAt
  clip.watch_ms = lab.now - shownAt
  clip.blind = lab.played < WATCH_S
  // 3. Fill the form and publish (same fixed think time for every build).
  await sleep(THINK_MS)
  await page.fill('input[data-triage-code]', '101B').catch(() => {})
  await page.selectOption('select.triage-apparatus-select', 'springboard:1m').catch(() => {})
  await page.click('.triage-letter.is-B', { timeout: 5_000 }).catch(() => {})
  let ready = await readLab(page)
  const keepWait = Date.now()
  while (!ready.keep && Date.now() - keepWait < 120_000) {
    await sleep(100)
    ready = await readLab(page)
  }
  clip.form_blocked_ms = Date.now() - keepWait
  if (ready.clip !== clip.clip) {
    await replaced(clip)
    continue
  }
  publishAt = ready.now
  publishWall = Date.now()
  await page.click('.triage-mobile-btn-keep', { timeout: 10_000 }).catch(() => {})
  lab = await readLab(page)
  clip.freezes = lab.freezes - clip.freezes0
  clip.alerts = lab.alerts - clip.alerts0
  delete clip.freezes0
  delete clip.alerts0
  clips.push(clip)
  previous = clip.clip
  process.stdout.write(`clip ${clips.length} wait ${Math.round(clip.wait_ms)} blocked ${Math.round(clip.blocked_ms)} taps ${clip.taps} freezes ${clip.freezes}${clip.blind ? ' BLIND' : ''}\n`)
}
// Let queued saves drain so the server sees them, but never time a reviewer on it.
const drainStart = Date.now()
await sleep(1_000)
const stats = await (await fetch(BASE + '/lab/stats')).json()
const events = await (await fetch(BASE + '/lab/events')).json()
await browser.close()

const decided = clips.filter((clip) => !clip.stuck)
const sum = (key) => decided.reduce((total, clip) => total + (clip[key] ?? 0), 0)
const pct = (values, q) => {
  const sorted = [...values].sort((a, b) => a - b)
  return sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))] : null
}
const waits = decided.map((clip) => clip.wait_ms + clip.blocked_ms + clip.form_blocked_ms)
const inconsistencies = switched + sum('taps') + sum('resubmits') + sum('reloads') + sum('freezes') + sum('alerts') + decided.filter((clip) => clip.blind).length + clips.filter((clip) => clip.stuck).length
const result = {
  profile: PROFILE,
  seed: SEED,
  minutes: (Date.now() - startedAt - (Date.now() - drainStart)) / 60_000,
  clips: decided.length,
  clips_per_min: decided.length / ((drainStart - startedAt) / 60_000),
  wait_ms: { mean: waits.reduce((a, b) => a + b, 0) / (waits.length || 1), p50: pct(waits, 0.5), p95: pct(waits, 0.95), total: waits.reduce((a, b) => a + b, 0) },
  first_frame_ms: { p50: pct(decided.map((c) => c.wait_ms), 0.5), p95: pct(decided.map((c) => c.wait_ms), 0.95) },
  blocked_ms: { p50: pct(decided.map((c) => c.blocked_ms + c.form_blocked_ms), 0.5), p95: pct(decided.map((c) => c.blocked_ms + c.form_blocked_ms), 0.95) },
  inconsistencies,
  inconsistencies_per_100: (100 * inconsistencies) / (decided.length || 1),
  breakdown: { switched, taps: sum('taps'), resubmits: sum('resubmits'), reloads: sum('reloads'), freezes: sum('freezes'), alerts: sum('alerts'), blind: decided.filter((c) => c.blind).length, stuck: clips.filter((c) => c.stuck).length },
  server: stats,
  mb_per_clip: Object.values(stats.bytes).reduce((a, b) => a + b, 0) / 1e6 / (decided.length || 1),
  telemetry_events: events.length,
  per_clip: clips,
}
if (args.out) fs.writeFileSync(args.out, JSON.stringify(result, null, 1))
const { per_clip: _perClip, server: _server, ...headline } = result
console.log(JSON.stringify(headline, null, 1))
