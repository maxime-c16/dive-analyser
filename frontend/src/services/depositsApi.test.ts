import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function mockFetch(handler: (url: string, init?: RequestInit) => unknown) {
  vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    const payload = handler(url, init)
    return {
      ok: true,
      json: async () => payload,
    } as Response
  })
}

describe('depositsApi', () => {
  it('lists pending batches, same-origin credentials', async () => {
    const { listPendingBatches } = await import('./depositsApi')
    mockFetch(() => ({ batches: [{ batch_id: 'b1', pending: 2 }] }))
    await expect(listPendingBatches()).resolves.toEqual([{ batch_id: 'b1', pending: 2 }])
    const [url, init] = vi.mocked(fetch).mock.calls[0]
    expect(url).toBe('/api/v1/deposits/pending')
    expect(init).toMatchObject({ credentials: 'same-origin' })
  })

  it('accepts a whole batch with an empty body when no ids are given', async () => {
    const { acceptBatch } = await import('./depositsApi')
    mockFetch((url, init) => {
      expect(url).toBe('/api/v1/deposits/batches/b1/accept')
      expect(JSON.parse(init?.body as string)).toEqual({})
      return { batch_id: 'b1', accepted: [1, 2] }
    })
    await expect(acceptBatch('b1')).resolves.toEqual({ batch_id: 'b1', accepted: [1, 2] })
  })

  it('accepts a subset when ids are given', async () => {
    const { acceptBatch } = await import('./depositsApi')
    mockFetch((url, init) => {
      expect(JSON.parse(init?.body as string)).toEqual({ dive_ids: [2] })
      return { batch_id: 'b1', accepted: [2] }
    })
    await expect(acceptBatch('b1', [2])).resolves.toEqual({ batch_id: 'b1', accepted: [2] })
  })

  it('peeks and redeems claims via POST bodies (token never in the URL)', async () => {
    const { claimTokenFromHash, peekClaim, redeemClaim } = await import('./depositsApi')
    expect(claimTokenFromHash('#t=tok123')).toBe('tok123')
    expect(claimTokenFromHash('')).toBe('')
    mockFetch(() => ({ batch_id: 'b1' }))
    await peekClaim('tok')
    const [peekUrl, peekInit] = vi.mocked(fetch).mock.calls[0]
    expect(peekUrl).toBe('/api/v1/deposits/claim/peek')
    expect(peekInit).toMatchObject({ method: 'POST' })
    expect(JSON.parse(peekInit?.body as string)).toEqual({ token: 'tok' })
    await redeemClaim('tok')
    const [url, init] = vi.mocked(fetch).mock.calls[1]
    expect(url).toBe('/api/v1/deposits/claim/redeem')
    expect(init).toMatchObject({ method: 'POST' })
    expect(init).not.toMatchObject({ credentials: 'same-origin' })
  })

  it('scopes review and accept calls to the diver and builds diver-aware links', async () => {
    const { acceptBatch, batchReviewPath, getBatch } = await import('./depositsApi')
    expect(batchReviewPath('b1', 7)).toBe('/deposits/b1?diver=7')
    expect(batchReviewPath('b1', null)).toBe('/deposits/b1')
    mockFetch(() => ({ batch_id: 'b1', accepted: [] }))
    await getBatch('b1', 7)
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/v1/deposits/batches/b1?diver_id=7')
    await acceptBatch('b1', undefined, 7)
    expect(vi.mocked(fetch).mock.calls[1][0]).toBe('/api/v1/deposits/batches/b1/accept?diver_id=7')
  })

  it('lists, releases and discards held emails (admin confirm)', async () => {
    const { discardHeldEmails, listHeldEmails, releaseHeldEmails, unscheduleEmails } = await import('./depositsApi')
    const group = { diver_id: 7, diver_name: 'Alice', user_id: 2, recipient_name: 'Alice', recipient_email: 'a@example.test', sessions: 2, clips: 5, queued_at: null }
    mockFetch(() => ({ groups: [group], total: 1, next_offset: null }))
    await expect(listHeldEmails()).resolves.toEqual({ groups: [group], total: 1, nextOffset: null, scheduled: [], scheduledTotal: 0, noAccount: [], noAccountTotal: 0 })
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/v1/deposits/outbox/held?offset=0')
    mockFetch((url, init) => {
      expect(url).toBe('/api/v1/deposits/outbox/release')
      expect(JSON.parse(init?.body as string)).toEqual({ groups: [{ diver_id: 7, user_id: 2 }] })
      return { released: 2 }
    })
    await expect(releaseHeldEmails([group])).resolves.toBe(2)
    mockFetch((url, init) => {
      expect(url).toBe('/api/v1/deposits/outbox/discard')
      expect(JSON.parse(init?.body as string)).toEqual({})
      return { discarded: 4 }
    })
    await expect(discardHeldEmails()).resolves.toBe(4)
    mockFetch((url, init) => {
      expect(url).toBe('/api/v1/deposits/outbox/release')
      expect(JSON.parse(init?.body as string)).toEqual({ groups: [{ diver_id: 7, user_id: 2 }], send_at: '2026-12-20T07:00:00.000Z' })
      return { released: 1, send_at: '2026-12-20T07:00:00' }
    })
    await expect(releaseHeldEmails([group], new Date('2026-12-20T07:00:00Z'))).resolves.toBe(1)
    mockFetch((url, init) => {
      expect(url).toBe('/api/v1/deposits/outbox/unschedule')
      expect(JSON.parse(init?.body as string)).toEqual({ groups: [{ diver_id: 7, user_id: 2 }] })
      return { held: 1 }
    })
    await expect(unscheduleEmails([group])).resolves.toBe(1)
  })

  it('reports an unavailable batch email preference when the call fails', async () => {
    const { getBatchEmailPref } = await import('./depositsApi')
    vi.mocked(fetch).mockResolvedValue({ ok: false, status: 500 } as Response)
    await expect(getBatchEmailPref()).rejects.toThrow()
  })
})
