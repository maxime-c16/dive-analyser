// Feed the same withheld clips to both methods. Identities are revealed only
// after choosing the review set, and only its confirmed IDs form the roster.
import { readFileSync } from 'node:fs'
import { solveSession, nextReview } from '../../frontend/src/components/session-video/diverSession.ts'
import { rankRotation } from '../../frontend/src/components/session-video/diverRotation.ts'

const { synthetic, sessions, visual } = JSON.parse(readFileSync(0, 'utf8'))
const turn = c => ({ id: c.id, rotation_key: 'session', rotation_t: c.t })
const label = c => ({ id: c.id, key: 'session', t: c.t, diver_ids: [c.diver] })
const ratio = (a, b) => b ? Number((a / b).toFixed(4)) : null
const report = []
for (const fraction of [0.2, 0.5, 0.8]) {
  const totals = new Map()
  function record(name, row, ranking, group) {
    const m = totals.get(name) ?? { n: 0, first: 0, three: 0, sorted: 0, correct: 0 }
    m.n++
    m.first += Number(ranking[0] === row.diver)
    m.three += Number(ranking.slice(0, 3).includes(row.diver))
    m.sorted += Number(group != null)
    m.correct += Number(group === row.diver)
    totals.set(name, m)
  }
  for (const session of sessions) {
    const clips = new Map(session.map(c => [c.id, c]))
    const similarity = (a, b) => {
      const x = clips.get(a), y = clips.get(b)
      if (x.video !== y.video || !x.palette.length || !y.palette.length) return
      const dot = (u, v) => u.reduce((sum, value, i) => sum + value * v[i], 0)
      const norm = Math.sqrt(dot(x.palette, x.palette) * dot(y.palette, y.palette))
      if (norm) return 2 * dot(x.palette, y.palette) / norm - 1
    }
    const pending = session.map(turn)
    const known = []
    const roster = new Set()
    let next = pending[0].id
    for (let i = 0; i < Math.floor(session.length * fraction); i++) {
      const row = clips.get(next)
      pending.splice(pending.findIndex(t => t.id === next), 1)
      known.push(label(row))
      roster.add(row.diver)
      next = nextReview(solveSession(pending, known, 'session', roster), row.diver)
    }
    const predictions = solveSession(pending, known, 'session', roster)
    const combined = visual && solveSession(pending, known, 'session', roster, similarity)
    for (const t of pending) {
      const row = clips.get(t.id)
      record('rotation', row, rankRotation(known, 'session', row.t))
      const m = predictions.get(t.id)
      record('session', row, m.ranking, m.group)
      if (combined) {
        const v = combined.get(t.id)
        record('session+palette', row, v.ranking, v.group)
      }
    }
  }
  for (const [model, m] of totals) {
    report.push({ fraction, model, remaining: m.n, first: ratio(m.first, m.n), top3: ratio(m.three, m.n),
      grouped: m.sorted, precision: ratio(m.correct, m.sorted), recall: ratio(m.correct, m.n) })
  }
}
console.log(JSON.stringify({ synthetic, sessions: sessions.length, report }, null, 2))
