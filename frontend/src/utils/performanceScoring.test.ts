import { describe, expect, it } from 'vitest'
import {
  ATHLETE_SCORE_10, GRADE_FLOORS, gradeForScore, performanceBarColor,
  performanceBorder, performanceColor, phaseScore10,
} from './performanceScoring'

const LETTERS = ['F', 'B', 'M', 'G', 'P'] as const

describe('personal note bands (docs/SCORING.md)', () => {
  it('maps each letter score to its own letter', () => {
    expect(LETTERS.map(letter => gradeForScore(ATHLETE_SCORE_10[letter]))).toEqual(LETTERS)
  })

  it('gives two-phase dives the band of their weighted score', () => {
    expect(gradeForScore(phaseScore10('G', 'P') as number)).toBe('P')
    expect(gradeForScore(phaseScore10('P', 'M') as number)).toBe('G')
    expect(gradeForScore(phaseScore10('P', 'G') as number)).toBe('G')
  })

  it.each([
    [GRADE_FLOORS.M - 2e-9, 'B', 'red'],
    [GRADE_FLOORS.M - 5e-10, 'M', 'amber'],
    [GRADE_FLOORS.G - 2e-9, 'M', 'amber'],
    [GRADE_FLOORS.G - 5e-10, 'G', 'green'],
    [GRADE_FLOORS.P, 'P', 'green'],
  ] as const)('colours score %s by its grade', (score, grade, color) => {
    expect(gradeForScore(score)).toBe(grade)
    expect(performanceColor(score)).toBe(`text-${color}-400`)
    expect(performanceBorder(score)).toBe(`border-${color}-500/50`)
    expect(performanceBarColor(score)).toBe(`bg-${color}-500`)
  })
})
