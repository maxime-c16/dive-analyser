#!/usr/bin/env node
// Triage lab server: serves a built frontend, mocks the triage API from
// captured fixtures, and pushes every /api byte through one shaped "phone
// link" that follows a seeded network trace (see traces.mjs).
//
//   node scripts/triage-lab/server.mjs --dist dist --fixtures .triage-lab/fixtures --port 4800
//
// Control endpoints (unshaped): POST /lab/start {profile, seed}, GET /lab/stats,
// GET /lab/events (telemetry the app posted).
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import { buildTrace, linkAt } from './traces.mjs'

const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, index, all) => {
  if (value.startsWith('--')) pairs.push([value.slice(2), all[index + 1]])
  return pairs
}, []))
const DIST = path.resolve(args.dist ?? 'dist')
const FIXTURES = path.resolve(args.fixtures ?? '.triage-lab/fixtures')
const PORT = Number(args.port ?? 4800)
// Server-side handling times measured in prod (funnel proxy p50, 2026-12-10).
const SERVER_MS = { patch: 180, list: 280, summary: 140, item: 120, other: 70, preview: 40 }
// The session original is 1080p60 HEVC at ~17 Mbit/s. A phone link below that
// can never buffer it: the request keeps its share of the link but delivers
// no playable bytes, which is what prod showed (stalls at readyState 0).
const ORIGINAL_KBPS = 17_000
const PUBLISHED_PREVIEW_TTL_MS = 20_000

const recorded = JSON.parse(fs.readFileSync(path.join(FIXTURES, 'recorded.json'), 'utf8'))
const fixtureItems = JSON.parse(fs.readFileSync(path.join(FIXTURES, 'items.json'), 'utf8'))

let state
let trace = buildTrace('wifi', 1)
let startedAt = Date.now()
let stats
let events = []

function reset(scenario = 'incomplete') {
  state = new Map(fixtureItems.map((item, index) => {
    const copy = structuredClone(item)
    if (scenario === 'pending' && index % 2 === 0) {
      Object.assign(copy, { triage_status: 'pending', diver_id: null, diver_name: null, dive_code: null, height: null, platform_type: null, performance: null })
    }
    return [copy.id, { item: copy, publishedAt: null, order: index }]
  }))
  stats = { bytes: {}, requests: {}, statuses: {}, aborted: 0, wasted_bytes: 0, patches: 0, socket_resets: 0 }
  events = []
}
reset()

const elapsed = () => Date.now() - startedAt
const link = () => linkAt(trace, elapsed())

function count(kind, status, bytes = 0) {
  stats.requests[kind] = (stats.requests[kind] ?? 0) + 1
  stats.statuses[`${kind}:${status}`] = (stats.statuses[`${kind}:${status}`] ?? 0) + 1
  stats.bytes[kind] = (stats.bytes[kind] ?? 0) + bytes
}

// ---- shaped link -----------------------------------------------------------
const writers = new Set()
const openSockets = new Set()
let resetDeadSegment = null

setInterval(() => {
  const now = link()
  if (now.kbps === 0) {
    // Long tunnels end in timeouts on the phone: drop every open connection once.
    if (now.into > 20_000 && resetDeadSegment !== now.start) {
      resetDeadSegment = now.start
      for (const socket of openSockets) socket.destroy()
      stats.socket_resets += 1
    }
    return
  }
  if (!writers.size) return
  let budget = (now.kbps * 1000 / 8) * 0.025
  const share = budget / writers.size
  for (const writer of [...writers]) {
    if (writer.res.destroyed) {
      writers.delete(writer)
      continue
    }
    if (writer.waste) {
      stats.wasted_bytes += share
      continue
    }
    const slice = writer.body.subarray(writer.offset, writer.offset + Math.max(1, Math.floor(share)))
    writer.offset += slice.length
    budget -= slice.length
    writer.res.write(slice)
    if (writer.offset >= writer.body.length) {
      writers.delete(writer)
      writer.res.end()
      writer.done()
    }
  }
}, 25)

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
async function waitAlive(res) {
  while (link().kbps === 0) {
    if (res.destroyed) return false
    await sleep(50)
  }
  return !res.destroyed
}

async function send(res, kind, status, headers, body = Buffer.alloc(0), waste = false) {
  if (!(await waitAlive(res))) return
  await sleep(link().rtt / 2)
  if (!(await waitAlive(res))) return
  res.writeHead(status, { 'Content-Length': waste ? 2_000_000_000 : body.length, ...headers })
  if (!body.length && !waste) {
    res.end()
    count(kind, status)
    return
  }
  await new Promise((resolve) => {
    const writer = { res, body, offset: 0, waste, done: resolve }
    writers.add(writer)
    res.on('close', () => {
      if (writers.has(writer)) {
        writers.delete(writer)
        stats.aborted += 1
      }
      resolve()
    })
  })
  count(kind, status, waste ? 0 : body.length)
}

// ---- mock API --------------------------------------------------------------
const json = (value) => Buffer.from(JSON.stringify(value))
const JSON_HEADERS = { 'Content-Type': 'application/json' }

function openItems(tab) {
  return [...state.values()]
    .filter(({ item }) => tab === 'pending'
      ? item.triage_status === 'pending' && !item.skipped_at
      : item.triage_status === 'kept' && item.dive_id == null)
    .sort((a, b) => a.order - b.order)
    .map(({ item }) => item)
}

function summary() {
  const base = JSON.parse(recorded['/api/v1/clip-triage/summary'].body)
  return { ...base, pending_count: openItems('pending').length, incomplete_count: openItems('incomplete').length }
}

function list(url) {
  const tab = url.searchParams.get('tab') ?? 'pending'
  const limit = Number(url.searchParams.get('limit') ?? 50)
  // Keyset cursor (the last clip sent), like prod: decisions between pages never shift the next page.
  const after = url.searchParams.get('cursor') ? Number(Buffer.from(url.searchParams.get('cursor'), 'base64url').toString()) : null
  const all = tab === 'recent' ? [] : openItems(tab)
  const start = after == null ? 0 : all.findIndex((item) => state.get(item.id).order > state.get(after).order)
  const rest = start === -1 ? [] : all.slice(start)
  const page = rest.slice(0, limit)
  const recordedList = Object.entries(recorded).find(([key]) => key.startsWith(`/api/v1/clip-triage/candidates?tab=${tab === 'pending' ? 'pending' : 'incomplete'}`))
  const base = recordedList ? JSON.parse(recordedList[1].body) : { divers: [] }
  const next = rest.length > limit ? Buffer.from(String(page[page.length - 1].id)).toString('base64url') : null
  return { ...base, items: page, total: all.length, has_more: next != null, next_cursor: next, rotation: [] }
}

function applyPatch(entry, patch) {
  const item = entry.item
  if (item.dive_id != null) return { status: 409, body: { detail: 'Clip is already published as a dive' } }
  for (const key of ['diver_id', 'dive_code', 'height', 'platform_type', 'performance', 'phase1_performance', 'phase2_performance', 'notes', 'visibility', 'trimmed_start_s', 'trimmed_end_s', 'modifiers']) {
    if (key in patch) item[key] = patch[key]
  }
  if (patch.skip) item.skipped_at = new Date().toISOString()
  if (patch.triage_status) item.triage_status = patch.triage_status
  if (patch.confirm_publish) {
    item.dive_id = 900_000 + item.id
    entry.publishedAt = Date.now()
  }
  return { status: 200, body: item }
}

function previewFile(id) {
  const file = path.join(FIXTURES, 'previews', `${id}.mp4`)
  return fs.existsSync(file) ? file : null
}

async function api(req, res, url) {
  const p = url.pathname
  let match
  if (req.method === 'POST' && p === '/api/v1/clip-triage/events') {
    const body = await readBody(req)
    try { events.push(...(JSON.parse(body).events ?? [])) } catch { /* ignore */ }
    await sleep(SERVER_MS.other)
    return send(res, 'events', 204, {})
  }
  if ((match = /^\/api\/v1\/clip-triage\/candidates\/(\d+)\/preview$/.exec(p))) {
    await sleep(SERVER_MS.preview)
    const entry = state.get(Number(match[1]))
    const file = previewFile(match[1])
    const gone = !entry || !file || (entry.publishedAt != null && Date.now() - entry.publishedAt > PUBLISHED_PREVIEW_TTL_MS)
    if (gone) return send(res, 'preview', 404, JSON_HEADERS, json({ detail: 'Preview not found' }))
    const data = fs.readFileSync(file)
    const etag = `"${match[1]}-${data.length}"`
    const headers = { 'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes', ETag: etag, 'Cache-Control': 'private, no-cache' }
    if (req.headers['if-none-match'] === etag) return send(res, 'preview', 304, { ETag: etag })
    const range = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range ?? '')
    if (range) {
      const start = range[1] ? Number(range[1]) : Math.max(0, data.length - Number(range[2]))
      const end = range[1] && range[2] ? Math.min(Number(range[2]), data.length - 1) : data.length - 1
      return send(res, 'preview', 206, { ...headers, 'Content-Range': `bytes ${start}-${end}/${data.length}` }, data.subarray(start, end + 1))
    }
    return send(res, 'preview', 200, headers, data)
  }
  if ((match = /^\/api\/v1\/session-videos\/(\d+)\/play$/.exec(p))) {
    await sleep(SERVER_MS.other)
    if (link().kbps >= ORIGINAL_KBPS) return send(res, 'original', 404, JSON_HEADERS, json({}))
    return send(res, 'original', 200, { 'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes' }, Buffer.alloc(0), true)
  }
  if ((match = /^\/api\/v1\/session-videos\/(\d+)\/images\/poster$/.exec(p))) {
    const owner = [...state.values()].find(({ item }) => String(item.session_video_id) === match[1])
    const file = owner && path.join(FIXTURES, 'previews', `${owner.item.id}.poster`)
    const body = file && fs.existsSync(file) ? fs.readFileSync(file) : Buffer.alloc(0)
    await sleep(SERVER_MS.other)
    return send(res, 'poster', body.length ? 200 : 404, { 'Content-Type': 'image/jpeg', 'Cache-Control': 'private, max-age=3600' }, body)
  }
  if ((match = /^\/api\/v1\/clip-triage\/candidates\/(\d+)$/.exec(p))) {
    const entry = state.get(Number(match[1]))
    if (req.method === 'PATCH') {
      const patch = JSON.parse((await readBody(req)) || '{}')
      await sleep(SERVER_MS.patch)
      if (!entry) return send(res, 'patch', 404, JSON_HEADERS, json({ detail: 'not found' }))
      stats.patches += 1
      const result = applyPatch(entry, patch)
      return send(res, 'patch', result.status, JSON_HEADERS, json(result.body))
    }
    await sleep(SERVER_MS.item)
    return entry ? send(res, 'item', 200, JSON_HEADERS, json(entry.item)) : send(res, 'item', 404, JSON_HEADERS, json({}))
  }
  if (p === '/api/v1/clip-triage/candidates') {
    await sleep(SERVER_MS.list)
    return send(res, 'list', 200, JSON_HEADERS, json(list(url)))
  }
  if (p === '/api/v1/clip-triage/summary') {
    await sleep(SERVER_MS.summary)
    return send(res, 'summary', 200, JSON_HEADERS, json(summary()))
  }
  await sleep(SERVER_MS.other)
  if (req.method !== 'GET') return send(res, 'other', 204, {})
  if (p === '/api/v1/auth/me') return send(res, 'other', 200, JSON_HEADERS, json(JSON.parse(recorded['/api/v1/bootstrap'].body).me))
  const exact = recorded[p + url.search] ?? recorded[p]
  if (exact) return send(res, 'other', exact.status, { 'Content-Type': exact.type || 'application/json' }, Buffer.from(exact.body))
  return send(res, 'other', 200, JSON_HEADERS, json({}))
}

function readBody(req) {
  return new Promise((resolve) => {
    let data = ''
    req.on('data', (chunk) => { data += chunk })
    req.on('end', () => resolve(data))
  })
}

// ---- static + control ------------------------------------------------------
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml', '.json': 'application/json', '.webmanifest': 'application/manifest+json', '.png': 'image/png', '.woff2': 'font/woff2' }
function serveStatic(res, pathname) {
  let file = path.join(DIST, decodeURIComponent(pathname))
  if (!file.startsWith(DIST) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) file = path.join(DIST, 'index.html')
  res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] ?? 'application/octet-stream' })
  fs.createReadStream(file).pipe(res)
}

const server = http.createServer((req, res) => {
  handle(req, res).catch((error) => {
    if (!res.headersSent && !res.destroyed) res.writeHead(400).end(String(error))
  })
})

async function handle(req, res) {
  const url = new URL(req.url, `http://${req.headers.host}`)
  if (url.pathname === '/lab/start') {
    const body = JSON.parse((await readBody(req)) || '{}')
    trace = buildTrace(body.profile ?? 'metro', Number(body.seed ?? 1))
    startedAt = Date.now()
    resetDeadSegment = null
    reset(body.scenario)
    res.writeHead(204).end()
    return
  }
  if (url.pathname === '/lab/link') {
    const body = JSON.parse((await readBody(req)) || '{}')
    trace = buildTrace(body.profile ?? 'wifi', Number(body.seed ?? 1))
    startedAt = Date.now()
    res.writeHead(204).end()
    return
  }
  if (url.pathname === '/lab/stats') {
    res.writeHead(200, JSON_HEADERS).end(JSON.stringify({ ...stats, elapsed_ms: elapsed(), link: link() }))
    return
  }
  if (url.pathname === '/lab/events') {
    res.writeHead(200, JSON_HEADERS).end(JSON.stringify(events))
    return
  }
  if (url.pathname.startsWith('/api/')) {
    openSockets.add(req.socket)
    req.socket.once('close', () => openSockets.delete(req.socket))
    try {
      await api(req, res, url)
    } catch (error) {
      if (!res.headersSent && !res.destroyed) res.writeHead(500).end(String(error))
    }
    return
  }
  serveStatic(res, url.pathname)
}
server.keepAliveTimeout = 120_000
// Loopback only: the lab serves private fixtures and clips without any login.
const HOST = process.env.TRIAGE_LAB_HOST ?? '127.0.0.1'
server.listen(PORT, HOST, () => console.log(`triage lab on http://${HOST}:${PORT} (dist ${DIST})`))
