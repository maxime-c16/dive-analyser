import { describe, expect, it } from 'vitest'
import { diveTime } from './diveTime'

describe('diveTime', () => {
  it('reads a server time without a zone as UTC', () => {
    expect(diveTime('2026-12-05T10:23:14').toISOString()).toBe('2026-12-05T10:23:14.000Z')
    expect(diveTime('2026-12-05T10:23:14.123456').getUTCHours()).toBe(10)
  })
  it('keeps the zone it is given', () => {
    expect(diveTime('2026-12-05T10:23:14Z').toISOString()).toBe('2026-12-05T10:23:14.000Z')
    expect(diveTime('2026-12-05T11:23:14+01:00').toISOString()).toBe('2026-12-05T10:23:14.000Z')
    expect(diveTime('2026-12-05T05:23:14-05:00').toISOString()).toBe('2026-12-05T10:23:14.000Z')
  })
  it('keeps a plain date on its day', () => {
    expect(diveTime('2026-12-05').getDate()).toBe(5)
    expect(diveTime('2026-12-05').getHours()).toBe(0)
  })
})
