#!/usr/bin/env node
// Read-only capture of triage lab fixtures from a live server: the triage API
// responses the page asks for, every incomplete clip, its preview and a few
// posters. GET only; the page's writes are answered locally and never sent.
// The output holds private clips and names: keep it under .triage-lab/.
//
//   E2E_BASE_URL=https://… E2E_TEST_EMAIL=… E2E_TEST_PASSWORD=… \
//   PROXY_TARGET=$E2E_BASE_URL npx vite --port 3917 &   # the app, proxied to that server
//   node scripts/triage-lab/capture.mjs .triage-lab/fixtures
import { chromium, request as pwRequest } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
const OUT = process.argv[2] ?? '.triage-lab/fixtures'
fs.mkdirSync(path.join(OUT, 'previews'), { recursive: true })
const BASE = process.env.E2E_BASE_URL, LOCAL = 'http://localhost:3917'
const api = await pwRequest.newContext({ baseURL: BASE })
const login = await api.post('/api/v1/auth/login', { data: { email: process.env.E2E_TEST_EMAIL, password: process.env.E2E_TEST_PASSWORD } })
if (!login.ok()) throw new Error('login ' + login.status())
const cookies = (await api.storageState()).cookies
const browser = await chromium.launch({ channel: 'chrome' })
const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true })
await ctx.addCookies(cookies.map((c) => ({ ...c, domain: 'localhost', secure: false, sameSite: 'Lax' })))
const page = await ctx.newPage()
const recorded = {}
await page.route('**/api/**', async (route) => {
  const req = route.request()
  if (req.method() !== 'GET') return route.fulfill({ status: 204, body: '' })
  if (/\/preview\b|\/play\b|\/images\//.test(req.url())) return route.abort()
  const res = await route.fetch()
  const u = new URL(req.url())
  const body = await res.text()
  recorded[u.pathname + u.search] = { status: res.status(), type: res.headers()['content-type'] ?? '', body }
  return route.fulfill({ response: res, body })
})
for (const p of ['/triage?tab=incomplete', '/triage']) {
  await page.goto(LOCAL + p)
  await page.waitForTimeout(6000)
}
// Every incomplete page through the cursor, plus each candidate's preview bytes.
const items = []
let cursor = null
for (let i = 0; i < 5; i++) {
  const q = `/api/v1/clip-triage/candidates?tab=incomplete&chronological=true&group_by_diver=true&limit=50${cursor ? '&cursor=' + cursor : ''}`
  const r = await api.get(q); const body = await r.text(); recorded[q] = { status: r.status(), type: 'application/json', body }
  const j = JSON.parse(body); items.push(...j.items)
  if (!j.has_more || !j.next_cursor) break
  cursor = j.next_cursor
}
fs.writeFileSync(path.join(OUT, 'recorded.json'), JSON.stringify(recorded, null, 1))
fs.writeFileSync(path.join(OUT, 'items.json'), JSON.stringify(items))
let bytes = 0
for (const it of items) {
  if (!it.preview_url) continue
  const r = await api.get(it.preview_url)
  if (!r.ok()) { console.log('preview', it.id, r.status()); continue }
  const b = await r.body(); bytes += b.length
  fs.writeFileSync(path.join(OUT, 'previews', `${it.id}.mp4`), b)
}
for (const it of items.slice(0, 30)) {
  if (!it.video_poster_url) continue
  const r = await api.get(it.video_poster_url)
  if (r.ok()) fs.writeFileSync(path.join(OUT, 'previews', `${it.id}.poster`), await r.body())
}
console.log('items', items.length, 'with preview', items.filter((i) => i.preview_url).length, 'MB', (bytes / 1e6).toFixed(0), 'recorded', Object.keys(recorded).length)
await browser.close()
