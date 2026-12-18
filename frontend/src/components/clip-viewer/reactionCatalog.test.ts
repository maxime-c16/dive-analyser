import { describe, expect, it } from 'vitest'
import { quickReactions } from './reactionCatalog'

describe('quick reactions', () => {
  it("a first offers its own reactions before the usual ones", () => {
    expect(quickReactions('G', [], 'first_dive').slice(0, 2).map((r) => r.kind)).toEqual(['unlocked', 'hauteur'])
    expect(quickReactions('P', [], 'first_perfect').slice(0, 2).map((r) => r.kind)).toEqual(['trou', 'dix'])
    expect(quickReactions('G', []).map((r) => r.kind)[0]).toBe('trou')
  })
})
