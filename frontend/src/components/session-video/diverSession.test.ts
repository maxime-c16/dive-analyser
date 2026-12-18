import { describe, expect, it } from 'vitest'
import { nextReview, solveSession } from './diverSession'

const roster = new Set([1, 2, 3])
const anchor = (id: number) => ({ id, t: 20 * id, key: 's', diver_ids: [1 + id % 3] })
const turn = (id: number) => ({ id, rotation_key: 's', rotation_t: 20 * id })
const known = Array.from({ length: 10 }, (_, i) => anchor(i))

describe('session review', () => {
  it('propagates an established order through several missing turns', () => {
    const matches = solveSession([10, 11, 12, 13].map(turn), known, 's', roster)
    expect([...matches.values()].map(m => m.ranking[0])).toEqual([2, 3, 1, 2])
    expect(nextReview(matches, 1)).toBe(12)
    expect(nextReview(matches, 2)).toBe(10)
  })

  it('uses later confirmations and never learns from a pending clip itself', () => {
    const future = Array.from({ length: 12 }, (_, i) => anchor(13 + i))
    const pending = [10, 11, 12].map(turn)
    const result = solveSession(pending, future, 's', roster)
    expect([...result.values()].map(m => m.ranking[0])).toEqual([2, 3, 1])
    expect(solveSession(pending, [...future, { ...anchor(10), diver_ids: [1] }], 's', roster)).toEqual(result)
  })

  it('abstains for unknown, stale, multi-diver and out-of-scope evidence', () => {
    const matches = solveSession([turn(10), { ...turn(11), rotation_key: 'other' }], [
      { ...anchor(1), key: 'other' }, { ...anchor(2), diver_ids: [1, 2] },
      { ...anchor(3), diver_ids: [88] }, { ...anchor(4), t: -900 },
    ], 's', roster)
    expect([...matches]).toEqual([[10, { group: null, margin: 0, ranking: [] }]])
    expect(solveSession([turn(10)], [anchor(1)], 's', roster).get(10)?.group).toBeNull()
  })

  it('waits for a majority of nearby confirmations even in a regular rotation', () => {
    const pending = Array.from({ length: 14 }, (_, i) => turn(10 + i))
    const result = solveSession(pending, known, 's', roster)
    expect(result.get(10)?.ranking[0]).toBe(2)
    expect([...result.values()].every(m => m.group == null)).toBe(true)
  })

  it('prioritizes uncertain turns when a group runs out and preserves ties', () => {
    const matches = new Map([
      [12, { group: 2, ranking: [2, 1], margin: 3 }],
      [18, { group: null, ranking: [2, 1], margin: 0.1 }],
      [21, { group: null, ranking: [1, 2], margin: 0.1 }],
    ])
    expect(nextReview(matches, 1)).toBe(18)
    expect(nextReview(matches, 2)).toBe(12)
    expect(nextReview(new Map(), 1)).toBeUndefined()
  })
})
