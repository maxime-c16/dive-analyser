// Sorts the clips that clearly show an already named diver, from how alike the
// take-off pictures of one session are. Only a reviewer's own answers count as
// references; a clip the extractor doubted is neither sorted nor a reference.

/** `diver_id` below zero: a diver named by someone else, hidden from this reviewer. */
export type LikenessPayload = {
  rule: { score: number; margin: number; nearest: number; least: number }
  clips: { id: number; t: number; state: 'pending' | 'named' | 'other'; diver_id: number | null; auto: boolean; doubt: boolean }[]
  similarity: string
}

/** What the reviewer did since the payload was read. */
export type LocalState = 'open' | 'manual' | 'closed' | { diver: number; auto: boolean; saved?: boolean; at?: number }

export type Likeness = {
  rule: LikenessPayload['rule']
  clips: LikenessPayload['clips']
  cosine: Int8Array
}

export type Sorted = { id: number; diver_id: number; t: number }

export function decodeLikeness(payload: LikenessPayload | null | undefined): Likeness | null {
  if (!payload?.clips?.length || !payload.similarity) return null
  const raw = atob(payload.similarity)
  const count = payload.clips.length
  if (raw.length !== count * count) return null
  const cosine = new Int8Array(raw.length)
  for (let i = 0; i < raw.length; i++) cosine[i] = (raw.charCodeAt(i) << 24) >> 24
  return { rule: payload.rule, clips: payload.clips, cosine }
}

/**
 * Clips that can be assigned without a tap, given every answer so far.
 * `unsaved`: also build on answers the server has not confirmed yet (what the screen shows at once).
 */
export function sortable(likeness: Likeness, local: ReadonlyMap<number, LocalState>, unsaved = false): Sorted[] {
  const { rule, clips, cosine } = likeness
  const count = clips.length
  const references: { row: number; diver: number }[] = []
  const open: number[] = []
  clips.forEach((clip, row) => {
    const now = local.get(clip.id)
    if (clip.doubt || now === 'closed' || now === 'manual') return
    if (typeof now === 'object') {
      if (!now.auto && (unsaved || now.saved !== false)) references.push({ row, diver: now.diver })
    } else if (now === 'open' || clip.state === 'pending') {
      open.push(row)
    } else if (clip.state === 'named' && clip.diver_id != null && !clip.auto) {
      references.push({ row, diver: clip.diver_id })
    }
  })
  const sorted: Sorted[] = []
  for (const row of open) {
    const byDiver = new Map<number, number[]>()
    for (const reference of references) {
      const scores = byDiver.get(reference.diver) ?? []
      scores.push(cosine[row * count + reference.row] / 127)
      byDiver.set(reference.diver, scores)
    }
    let best: { diver: number; score: number; references: number } | null = null
    let second = -1
    for (const [diver, scores] of byDiver) {
      const top = scores.sort((a, b) => b - a).slice(0, rule.nearest)
      const score = top.reduce((sum, value) => sum + value, 0) / top.length
      if (!best || score > best.score) {
        if (best) second = best.score
        best = { diver, score, references: scores.length }
      } else if (score > second) {
        second = score
      }
    }
    // A negative diver stands for one this reviewer cannot see: it competes, it never receives.
    if (best && best.diver >= 0 && best.references >= rule.least && best.score >= rule.score && best.score - second >= rule.margin) {
      sorted.push({ id: clips[row].id, diver_id: best.diver, t: clips[row].t })
    }
  }
  return sorted
}
