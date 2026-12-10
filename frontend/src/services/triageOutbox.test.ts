import { describe, expect, it, vi } from 'vitest'
import { createTriageOutbox, patchApplied } from './triageOutbox'
import type { CandidatePatch, ClipCandidate } from './clipTriageApi'

const clip = (id: number, fields: Partial<ClipCandidate> = {}) => ({ id, triage_status: 'pending', dive_id: null, skipped_at: null, ...fields }) as ClipCandidate
const networkError = () => Object.assign(new Error('Network Error'), { response: undefined })
const httpError = (status: number) => Object.assign(new Error(`HTTP ${status}`), { response: { status } })

async function until(check: () => boolean, ms = 2_000) {
  const start = Date.now()
  while (!check()) {
    if (Date.now() - start > ms) throw new Error('timed out')
    await new Promise((resolve) => setTimeout(resolve, 5))
  }
}

function memoryStorage() {
  const data = new Map<string, string>()
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
    removeItem: (key: string) => void data.delete(key),
    data,
  }
}

describe('triage outbox', () => {
  it('retries a change through a dropped connection and resolves once stored', async () => {
    let online = false
    const send = vi.fn(async (id: number, patch: CandidatePatch) => {
      if (!online) throw networkError()
      return clip(id, patch as Partial<ClipCandidate>)
    })
    const outbox = createTriageOutbox({ send, read: async (id) => clip(id), backoffMs: [10] })
    const saved = outbox.send(1, { triage_status: 'rejected' }, 'reject')
    await until(() => send.mock.calls.length >= 2)
    expect(outbox.decidedIds()).toEqual(new Set([1]))
    online = true
    outbox.wake()
    await expect(saved).resolves.toMatchObject({ id: 1, triage_status: 'rejected' })
    expect(outbox.pending()).toHaveLength(0)
  })

  it('sends changes to one clip in order, and different clips side by side', async () => {
    const order: string[] = []
    const send = vi.fn(async (id: number, patch: CandidatePatch) => {
      order.push(`${id}:${patch.notes}`)
      await new Promise((resolve) => setTimeout(resolve, 10))
      return clip(id)
    })
    const outbox = createTriageOutbox({ send, read: async (id) => clip(id), parallel: 2 })
    await Promise.all([
      outbox.send(1, { notes: 'a' }, 'publish'),
      outbox.send(1, { notes: 'b' }, 'undo'),
      outbox.send(2, { notes: 'c' }, 'publish'),
    ])
    expect(order).toEqual(['1:a', '2:c', '1:b'])
  })

  it('folds waiting field edits into the decision that follows', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => { release = resolve })
    const patches: CandidatePatch[] = []
    const send = vi.fn(async (id: number, patch: CandidatePatch) => {
      patches.push(patch)
      if (id === 9) await gate
      return clip(id)
    })
    const outbox = createTriageOutbox({ send, read: async (id) => clip(id), parallel: 1 })
    const blocker = outbox.send(9, { notes: 'x' }, 'publish')
    const field = outbox.send(1, { dive_code: '101B' }, 'autosave')
    const decision = outbox.send(1, { triage_status: 'kept', confirm_publish: true }, 'publish')
    release()
    await Promise.all([blocker, field, decision])
    expect(patches).toEqual([{ notes: 'x' }, { dive_code: '101B', triage_status: 'kept', confirm_publish: true }])
  })

  it('accepts a 409 after an uncertain attempt when the clip already holds the change', async () => {
    const send = vi.fn()
      .mockRejectedValueOnce(networkError())
      .mockRejectedValueOnce(httpError(409))
    const read = vi.fn(async (id: number) => clip(id, { triage_status: 'kept', dive_id: 42 }))
    const outbox = createTriageOutbox({ send, read, backoffMs: [5] })
    await expect(outbox.send(3, { triage_status: 'kept', confirm_publish: true }, 'publish')).resolves.toMatchObject({ dive_id: 42 })
    expect(read).toHaveBeenCalledWith(3, expect.any(AbortSignal))
  })

  it('reports a real refusal without retrying it', async () => {
    const send = vi.fn().mockRejectedValue(httpError(403))
    const failed = vi.fn()
    const outbox = createTriageOutbox({ send, read: async (id) => clip(id), onFailed: failed })
    await expect(outbox.send(4, { skip: true }, 'skip')).rejects.toMatchObject({ response: { status: 403 } })
    expect(send).toHaveBeenCalledTimes(1)
    expect(failed).toHaveBeenCalledWith(expect.objectContaining({ candidateId: 4 }), 403)
    expect(outbox.failures()).toBe(1)
  })

  it('stops retrying a change the server keeps failing', async () => {
    const send = vi.fn().mockRejectedValue(httpError(500))
    const failed = vi.fn()
    const outbox = createTriageOutbox({ send, read: async (id) => clip(id), backoffMs: [1], onFailed: failed })
    await expect(outbox.send(6, { skip: true }, 'skip')).rejects.toMatchObject({ response: { status: 500 } })
    expect(send).toHaveBeenCalledTimes(8)
    expect(failed).toHaveBeenCalledWith(expect.objectContaining({ candidateId: 6 }), 500)
  })

  it('answers every waiting caller once closed, and refuses new changes', async () => {
    const outbox = createTriageOutbox({ send: async () => { throw networkError() }, read: async (id) => clip(id), backoffMs: [60_000] })
    const waiting = outbox.send(7, { skip: true }, 'skip')
    outbox.dispose()
    await expect(waiting).rejects.toThrow('closed')
    await expect(outbox.send(8, { skip: true }, 'skip')).rejects.toThrow('closed')
  })

  it('keeps waiting changes across a reload and sends them on the next visit', async () => {
    const storage = memoryStorage()
    const first = createTriageOutbox({ send: async () => { throw networkError() }, read: async (id) => clip(id), storage, storageKey: 'k', backoffMs: [60_000] })
    void first.send(5, { skip: true }, 'skip').catch(() => {})
    await until(() => storage.data.has('k'))
    first.dispose()

    const send = vi.fn(async (id: number) => clip(id, { skipped_at: 'now' }))
    const second = createTriageOutbox({ send, read: async (id) => clip(id), storage, storageKey: 'k' })
    expect(second.decidedIds()).toEqual(new Set([5]))
    await until(() => second.pending().length === 0)
    expect(send).toHaveBeenCalledWith(5, { skip: true }, expect.any(AbortSignal))
    expect(storage.data.has('k')).toBe(false)
  })

  it('checks every requested field before accepting a replayed change', () => {
    expect(patchApplied({ triage_status: 'kept', dive_code: '101b' }, clip(1, { triage_status: 'kept', dive_code: '101B' }))).toBe(true)
    expect(patchApplied({ triage_status: 'kept', dive_code: '101B' }, clip(1, { triage_status: 'kept', dive_code: '103B' }))).toBe(false)
    expect(patchApplied({ skip: true }, clip(1))).toBe(false)
    expect(patchApplied({ confirm_publish: true }, clip(1, { publish_requested: true }))).toBe(true)
    expect(patchApplied({ confirm_publish: false }, clip(1, { publish_requested: true }))).toBe(false)
    expect(patchApplied({ confirm_publish: false }, clip(1, { publish_requested: false }))).toBe(true)
  })

  it('checks every requested field, including trims, ratings, modifiers and reasons', () => {
    const kept = clip(1, {
      triage_status: 'rejected',
      reject_reason: 'duplicate',
      trimmed_start_s: 3.25,
      trimmed_end_s: 6.5,
      effective_start_s: 3.25,
      effective_end_s: 6.5,
      video_duration_seconds: 6.5,
      phase1_performance: 'B',
      phase2_performance: null,
      partner_performance: 'C',
      modifiers: ['HU', 'DB'],
    })
    expect(patchApplied({ triage_status: 'rejected', reject_reason: 'duplicate' }, kept)).toBe(true)
    expect(patchApplied({ triage_status: 'rejected', reject_reason: 'other' }, kept)).toBe(false)
    expect(patchApplied({ trimmed_start_s: 3.251, trimmed_end_s: 9 }, kept)).toBe(true)
    expect(patchApplied({ trimmed_start_s: 2, trimmed_end_s: 6.5 }, kept)).toBe(false)
    expect(patchApplied({ trimmed_start_s: null, trimmed_end_s: null }, kept)).toBe(false)
    expect(patchApplied({ phase1_performance: 'B', partner_performance: 'C' }, kept)).toBe(true)
    expect(patchApplied({ phase2_performance: 'A' }, kept)).toBe(false)
    expect(patchApplied({ partner_performance: null }, kept)).toBe(false)
    expect(patchApplied({ modifiers: ['DB', 'HU'] }, kept)).toBe(true)
    expect(patchApplied({ modifiers: ['DB'] }, kept)).toBe(false)
    expect(patchApplied({ additional_diver_ids: [] }, kept)).toBe(true)
    expect(patchApplied({ additional_diver_ids: [9] }, kept)).toBe(false)
  })

  it('reports an uncertain retry that withdrew a publish the clip still requests', async () => {
    const send = vi.fn()
      .mockRejectedValueOnce(networkError())
      .mockRejectedValueOnce(httpError(409))
    const read = vi.fn().mockResolvedValue(clip(5, { publish_requested: true }))
    const onFailed = vi.fn()
    const outbox = createTriageOutbox({ send, read, backoffMs: [5], onFailed })
    await expect(outbox.send(5, { confirm_publish: false }, 'save_draft')).rejects.toMatchObject({ response: { status: 409 } })
    expect(onFailed).toHaveBeenCalledWith(expect.objectContaining({ candidateId: 5 }), 409)
    outbox.dispose()
  })

  it('reports a change once checking it keeps failing on the server', async () => {
    const send = vi.fn()
      .mockRejectedValueOnce(networkError())
      .mockRejectedValue(httpError(409))
    const read = vi.fn().mockRejectedValue(httpError(503))
    const onFailed = vi.fn()
    const outbox = createTriageOutbox({ send, read, backoffMs: [1], onFailed })
    await expect(outbox.send(6, { skip: true }, 'skip')).rejects.toMatchObject({ response: { status: 409 } })
    expect(read).toHaveBeenCalledTimes(8)
    expect(onFailed).toHaveBeenCalledWith(expect.objectContaining({ candidateId: 6 }), 409)
    outbox.dispose()
  })

  it('reports an uncertain retry whose omitted field never landed', async () => {
    const send = vi.fn()
      .mockRejectedValueOnce(networkError())
      .mockRejectedValueOnce(httpError(409))
    const read = vi.fn().mockResolvedValue(clip(4, { triage_status: 'kept', modifiers: [] }))
    const onFailed = vi.fn()
    const outbox = createTriageOutbox({ send, read, backoffMs: [5], onFailed })
    await expect(outbox.send(4, { triage_status: 'kept', modifiers: ['HU'] }, 'publish')).rejects.toMatchObject({ response: { status: 409 } })
    expect(read).toHaveBeenCalledTimes(1)
    expect(onFailed).toHaveBeenCalledWith(expect.objectContaining({ candidateId: 4 }), 409)
    outbox.dispose()
  })
})
