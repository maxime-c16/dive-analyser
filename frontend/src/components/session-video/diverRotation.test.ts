import { describe, expect, it } from 'vitest'
import { rankRotation, type RotationEntry } from './diverRotation'

let nextId = 1
function turns(order: number[], start: number, spacing: number): RotationEntry[] {
  return order.map((diver, index) => ({ id: nextId++, key: 's1', t: start + index * spacing, diver_ids: [diver] }))
}

describe('rankRotation', () => {
  it('predicts the next diver in a steady rotation', () => {
    const history = turns([1, 2, 3, 4, 1, 2, 3, 4, 1, 2], 0, 20)
    expect(rankRotation(history, 's1', 200)[0]).toBe(3)
  })

  it('uses dives after the clip when reviewing a skipped one', () => {
    const before = turns([1, 2, 3, 4, 1, 2], 0, 20)
    const after = turns([4, 1, 2, 3], 140, 20)
    expect(rankRotation([...before, ...after], 's1', 120)[0]).toBe(3)
  })

  it('follows a changed order and drops a diver who left', () => {
    // Diver 5 dived once long ago; 2 and 3 swapped places in the queue.
    const history = [
      { id: 900, key: 's1', t: -400, diver_ids: [5] },
      ...turns([1, 2, 3, 4, 1, 3, 2, 4, 1, 3], 0, 20),
    ]
    const ranked = rankRotation(history, 's1', 200)
    expect(ranked[0]).toBe(2)
    expect(ranked.indexOf(5)).toBe(ranked.length - 1)
  })

  it('ignores other sessions, the clip itself and far-away dives', () => {
    const history: RotationEntry[] = [
      { id: 1, key: 's2', t: 100, diver_ids: [7] },
      { id: 2, key: 's1', t: 100, diver_ids: [8] },
      { id: 3, key: 's1', t: 5000, diver_ids: [9] },
    ]
    expect(rankRotation(history, 's1', 100, 2)).toEqual([])
    expect(rankRotation(history, null, 100)).toEqual([])
  })
})
