/** One assigned clip on a session clock: who dived, and when. */
export type RotationEntry = { id: number; key: string; t: number; diver_ids: number[] }

const WINDOW_S = 900
/** A diver out much longer than one round has probably left the rotation. */
const LATE_FACTOR = 1.2

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b)
  const mid = sorted.length >> 1
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
}

/**
 * Divers most likely to be in the clip at `t`, best first. Divers take turns, so the
 * likeliest is the one who has been out for about one round, measured from both sides of
 * the clip. The round length comes from the session itself, so the order can drift.
 */
export function rankRotation(
  entries: Iterable<RotationEntry>,
  key: string | null | undefined,
  t: number | null | undefined,
  excludeId?: number,
): number[] {
  if (!key || t == null) return []
  const times = new Map<number, Set<number>>()
  for (const entry of entries) {
    if (entry.key !== key || entry.id === excludeId || Math.abs(entry.t - t) > WINDOW_S) continue
    for (const diverId of entry.diver_ids) {
      if (!times.has(diverId)) times.set(diverId, new Set())
      times.get(diverId)!.add(entry.t)
    }
  }
  const gaps: number[] = []
  for (const set of times.values()) {
    const sorted = [...set].sort((a, b) => a - b)
    for (let i = 1; i < sorted.length; i++) gaps.push(sorted[i] - sorted[i - 1])
  }
  const round = gaps.length >= 3 ? median(gaps) : null
  const scored = [...times].map(([diverId, set]) => {
    let before = -Infinity
    let after = Infinity
    for (const at of set) {
      if (at <= t) before = Math.max(before, at)
      else after = Math.min(after, at)
    }
    let gap = Math.min(t - before, after - t, WINDOW_S)
    if (round != null && gap > LATE_FACTOR * round) gap = 2 * LATE_FACTOR * round - gap
    return { diverId, gap, before }
  })
  return scored
    .sort((a, b) => b.gap - a.gap || a.before - b.before)
    .map((entry) => entry.diverId)
}
