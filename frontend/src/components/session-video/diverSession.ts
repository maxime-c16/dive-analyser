import { rankRotation, type RotationEntry } from './diverRotation.ts'

export type Turn = { id: number; rotation_key?: string; rotation_t?: number }
export type Match = {
  ranking: number[]
  // Relative support, not a calibrated probability of correct identification.
  margin: number
  group: number | null
}
type Node = { id: number; t: number; diver?: number }
type Scores = Map<number, number>

function median(values: number[]) {
  const x = values.sort((a, b) => a - b)
  return (x[Math.floor((x.length - 1) / 2)] + x[Math.floor(x.length / 2)]) / 2
}

// An unknown turn must not teach the model a shortcut between its neighbours.
// Count only adjacent, confirmed solo turns. Propagate soft preferences in
// both directions, resetting at a confirmed turn or a gap in the sequence.
function messages(nodes: Node[], local: Map<number, Scores>, cadence: number) {
  const edges = new Map<number, Scores>()
  const result = new Map<number, Scores>()
  for (let i = 1; i < nodes.length; i++) {
    const a = nodes[i - 1], b = nodes[i]
    if (a.diver == null || b.diver == null || Math.abs(a.t - b.t) > 2 * cadence) continue
    const row = edges.get(a.diver) ?? new Map<number, number>()
    row.set(b.diver, (row.get(b.diver) ?? 0) + 1)
    edges.set(a.diver, row)
  }
  let belief: Scores = new Map()
  for (const [i, node] of nodes.entries()) {
    if (node.diver != null) {
      belief = new Map([[node.diver, 1]])
      continue
    }
    const weights = local.get(node.id)!
    const influence: Scores = new Map()
    const delta = i ? Math.abs(node.t - nodes[i - 1].t) : Infinity
    if (delta <= 2 * cadence && delta >= 0.3 * cadence) {
      for (const [from, mass] of belief) {
        const row = edges.get(from)
        const total = row ? Array.from(row.values()).reduce((a, b) => a + b, 0) : 0
        for (const to of weights.keys()) {
          const preference = from === to ? -0.75 : 2 * (row?.get(to) ?? 0) / (total + 2)
          influence.set(to, (influence.get(to) ?? 0) + mass * preference)
        }
      }
    }
    result.set(node.id, influence)
    belief = new Map()
    let sum = 1 // retain mass for an unseen diver
    for (const [diver, weight] of weights) {
      const value = Math.exp(weight + (influence.get(diver) ?? 0))
      belief.set(diver, value)
      sum += value
    }
    for (const [diver, value] of belief) belief.set(diver, value / sum)
  }
  return result
}

/** Use only assignments from this clock: a reviewer's, or DiverID's. No rotation guess becomes a label. */
export function solveSession(
  turns: Turn[], entries: RotationEntry[], key: string, roster: Set<number>,
): Map<number, Match> {
  const pending = turns.filter(c => c.rotation_key === key && Number.isFinite(c.rotation_t))
  const hidden = new Set(pending.map(c => c.id))
  const anchors = entries.filter(e => e.key === key && !hidden.has(e.id) && Number.isFinite(e.t)
    && e.diver_ids.length === 1 && roster.has(e.diver_ids[0]))
  const nodes: Node[] = [
    ...anchors.map(e => ({ id: e.id, t: e.t, diver: e.diver_ids[0] })),
    ...pending.map(c => ({ id: c.id, t: c.rotation_t! })),
  ].sort((a, b) => a.t - b.t || a.id - b.id)
  const gaps = nodes.slice(1).map((n, i) => n.t - nodes[i].t).filter(g => g > 0 && g <= 900)
  const cadence = gaps.length ? median(gaps) : 0
  const positions = new Map(nodes.map((n, i) => [n.id, i]))
  const local = new Map<number, Scores>()
  const supported = new Map<number, Set<number>>()
  for (const target of pending) {
    const t = target.rotation_t!
    const near = anchors.filter(e => Math.abs(e.t - t) <= 900)
    const unknownCount = pending.filter(c => Math.abs(c.rotation_t! - t) <= 900).length
    // Sparse confirmations make skipped rounds look like a different cycle.
    // Keep ranking, but wait for a local majority before grouping.
    const enoughContext = near.length > unknownCount
    const rotation = rankRotation(near, key, t)
    const visits = new Map<number, RotationEntry[]>()
    const periods: number[] = []
    const lengths: number[] = []
    for (const e of near.sort((a, b) => a.t - b.t)) {
      const id = e.diver_ids[0]
      const history = visits.get(id) ?? []
      if (history.length) {
        const gap = e.t - history[history.length - 1].t
        if (gap > 0) {
          periods.push(gap)
          lengths.push(positions.get(e.id)! - positions.get(history[history.length - 1].id)!)
        }
      }
      history.push(e)
      visits.set(id, history)
    }
    const period = periods.length >= 3 ? median(periods) : 0
    // A round can be clearer in turns than seconds when athletes hesitate.
    // Learn the most repeated length locally, with no fixed roster size.
    const counts = new Map<number, number>()
    for (const n of lengths) counts.set(n, (counts.get(n) ?? 0) + 1)
    const [cycle, votes] = [...counts].sort((a, b) => b[1] - a[1])[0] ?? [0, 0]
    const stable = cycle >= 2 && votes >= 3 && votes >= lengths.length * 0.4
    const scores: Scores = new Map()
    const evidence = new Set<number>()
    for (const [index, id] of rotation.entries()) {
      const history = visits.get(id)!
      const distances = history.map(e => Math.abs(e.t - t))
      const nearest = Math.min(...distances)
      // A diver can return after several rounds. Penalize extrapolation and
      // timing drift. A recent appearance is evidence against an immediate repeat.
      const offsets = history.map(e => positions.get(e.id)! - positions.get(target.id)!)
      const steps = Math.min(...offsets.map(Math.abs))
      const repeats = stable && steps === cycle
      const bracketed = offsets[0] < 0 && offsets[offsets.length - 1] > 0
      let phase = 0
      if (period > 0) {
        const rounds = Math.round(nearest / period)
        const error = Math.abs(nearest / period - rounds)
        phase = rounds === 0 ? -1 : Math.exp(-20 * error ** 2) / rounds
        if (enoughContext && history.length >= 2 && rotation.length >= 2 && (
          (repeats && phase > 0.45) || (bracketed && phase > 0.8 && !stable)
        )) evidence.add(id)
      }
      scores.set(id, 1 / (1 + index) + 1.6 * phase + (repeats ? 1.5 : 0))
    }
    local.set(target.id, scores)
    supported.set(target.id, evidence)
  }
  const forward = messages(nodes, local, cadence)
  const backward = messages([...nodes].reverse(), local, cadence)
  const matches = new Map<number, Match>()
  for (const [clip, scores] of local) {
    for (const [id, value] of scores) {
      scores.set(id, value + (forward.get(clip)?.get(id) ?? 0) + (backward.get(clip)?.get(id) ?? 0))
    }
    const ranking = Array.from(scores.keys()).sort((a, b) => scores.get(b)! - scores.get(a)!)
    const margin = ranking.length < 2 ? 0 : scores.get(ranking[0])! - scores.get(ranking[1])!
    const group = margin >= 2 && supported.get(clip)!.has(ranking[0]) ? ranking[0] : null
    matches.set(clip, { ranking, group, margin })
  }
  return matches
}

/** Continue the confirmed diver's group, then review uncertain clips that
 * can inform nearby predictions. Preserve the server order for ties. */
export function nextReview(matches: Map<number, Match>, diver: number) {
  const rows = Array.from(matches)
  const same = rows.filter(([, m]) => m.group === diver)
  if (same.length) return same.sort((a, b) => b[1].margin - a[1].margin)[0][0]
  return rows.filter(([, m]) => m.group == null).sort((a, b) => a[1].margin - b[1].margin)[0]?.[0]
    ?? rows[0]?.[0]
}
