import { describe, expect, it } from 'vitest'
import { decodeLikeness, sortable, type LikenessPayload, type LocalState } from './diverLikeness'
import shared from './diverLikeness.fixture.json'

const rule = { score: 0.4, margin: 0.4, nearest: 3, least: 2 }

function payload(groups: number[], states: Partial<LikenessPayload['clips'][number]>[]): LikenessPayload {
  // Same group: cosine 0.9; other group: -0.3.
  const count = groups.length
  const bytes = new Int8Array(count * count)
  for (let a = 0; a < count; a++) {
    for (let b = 0; b < count; b++) bytes[a * count + b] = a === b ? 127 : groups[a] === groups[b] ? 114 : -38
  }
  return {
    rule,
    clips: groups.map((_, index) => ({
      id: index + 1, t: index * 60, state: 'pending' as const, diver_id: null, auto: false, doubt: false, ...states[index],
    })),
    similarity: btoa(String.fromCharCode(...new Uint8Array(bytes.buffer))),
  }
}

const named = (diver_id: number) => ({ state: 'named' as const, diver_id })

describe('sortable', () => {
  it('assigns a clip that matches two named clips of one diver', () => {
    const likeness = decodeLikeness(payload([0, 0, 0, 1, 1], [named(7), named(7), {}, named(8), {}]))!
    expect(sortable(likeness, new Map())).toEqual([{ id: 3, diver_id: 7, t: 120 }])
  })

  it('counts the answers given since the page loaded', () => {
    const likeness = decodeLikeness(payload([0, 0, 0, 1, 1, 1], [named(7), {}, {}, {}, {}, {}]))!
    const local = new Map<number, LocalState>([[2, { diver: 7, auto: false }], [4, { diver: 8, auto: false }]])
    expect(sortable(likeness, local).map((item) => item.id)).toEqual([3])
  })

  it('does not build on an answer the server has not confirmed', () => {
    const likeness = decodeLikeness(payload([0, 0, 0], [named(7), {}, {}]))!
    const unsaved = new Map<number, LocalState>([[2, { diver: 7, auto: false, saved: false }]])
    expect(sortable(likeness, unsaved)).toEqual([])
    unsaved.set(2, { diver: 7, auto: false, saved: true })
    expect(sortable(likeness, unsaved).map((item) => item.id)).toEqual([3])
  })

  it('never uses an automatic assignment or a doubted clip as a reference', () => {
    const states = [named(7), { ...named(7), auto: true }, {}, { ...named(7), doubt: true }]
    const likeness = decodeLikeness(payload([0, 0, 0, 0], states))!
    expect(sortable(likeness, new Map())).toEqual([])
    expect(sortable(likeness, new Map<number, LocalState>([[2, { diver: 7, auto: true }]]))).toEqual([])
  })

  it('leaves doubted, skipped, rejected and undone clips to the reviewer', () => {
    const states = [named(7), named(7), { doubt: true }, { state: 'other' as const }, {}, {}]
    const likeness = decodeLikeness(payload([0, 0, 0, 0, 0, 0], states))!
    const local = new Map<number, LocalState>([[5, 'closed'], [6, 'manual']])
    expect(sortable(likeness, local)).toEqual([])
  })

  it('does not choose between two divers who look alike', () => {
    const likeness = decodeLikeness(payload([0, 0, 0, 0, 0], [named(7), named(7), named(8), named(8), {}]))!
    expect(sortable(likeness, new Map())).toEqual([])
  })

  it('ignores a payload whose matrix does not fit', () => {
    expect(decodeLikeness({ ...payload([0, 0], []), similarity: btoa('abc') })).toBeNull()
    expect(decodeLikeness(null)).toBeNull()
  })
})

it('sorts the same clips as the server on the shared case', () => {
  // backend/tests/test_clip_identity.py reads the same file.
  const likeness = {
    rule: shared.rule,
    clips: shared.clips as LikenessPayload['clips'],
    cosine: Int8Array.from(shared.steps),
  }
  expect(sortable(likeness, new Map()).map((item) => [item.id, item.diver_id])).toEqual(shared.sorted)
  expect(shared.clips.some((clip) => (clip.diver_id ?? 0) < 0)).toBe(true)
  expect(shared.sorted.every(([, diver]) => diver >= 0)).toBe(true)
})
