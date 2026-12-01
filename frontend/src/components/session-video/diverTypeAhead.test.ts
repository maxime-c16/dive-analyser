import { describe, expect, it } from 'vitest'
import { isNameKey, rankDivers } from './diverTypeAhead'

const roster = [
  { id: 1, display_name: 'Maxime Cauchy' },
  { id: 2, display_name: 'Léo Martin' },
  { id: 3, display_name: 'Mathilde Roux' },
  { id: 4, display_name: 'Émilie Blanc' },
  { id: 5, display_name: 'Samuel Xu' },
]
const names = (query: string) => rankDivers(query, roster).map((diver) => diver.display_name)

describe('rankDivers', () => {
  it('ranks name prefix, then word prefix, then initials and in-order letters', () => {
    expect(names('ma')).toEqual(['Maxime Cauchy', 'Mathilde Roux', 'Léo Martin'])
    expect(names('mc')[0]).toBe('Maxime Cauchy')
    expect(names('maxc')[0]).toBe('Maxime Cauchy')
    expect(names('lm')[0]).toBe('Léo Martin')
  })

  it('folds accents and forgives one typo once three letters are typed', () => {
    expect(names('emi')).toEqual(['Émilie Blanc'])
    expect(names('mxe')).toEqual(['Maxime Cauchy'])
    expect(names('mtahilde')).toEqual(['Mathilde Roux'])
    expect(names('mxa')[0]).toBe('Maxime Cauchy')
    expect(names('zz')).toEqual([])
  })

  it('keeps roster order on ties and honours the limit', () => {
    expect(rankDivers('m', roster, 2).map((diver) => diver.id)).toEqual([1, 3])
  })
})

describe('isNameKey', () => {
  it('accepts letters only', () => {
    expect(['a', 'Z', 'é', 'ç'].every(isNameKey)).toBe(true)
    expect(['1', ' ', 'Enter', '-'].some(isNameKey)).toBe(false)
  })
})
