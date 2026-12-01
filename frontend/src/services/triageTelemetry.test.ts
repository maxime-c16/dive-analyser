import { describe, expect, it, vi } from 'vitest'
import { createTriageTelemetry } from './triageTelemetry'

describe('triage telemetry', () => {
  it('batches events in order and keeps them when the network fails', async () => {
    vi.useFakeTimers()
    const bodies: { client_session: string; events: { seq: number; event: string }[] }[] = []
    let online = false
    const telemetry = createTriageTelemetry(async (body) => {
      if (!online) throw new Error('offline')
      bodies.push(JSON.parse(body))
      return true
    }, true)

    telemetry.track('clip_shown', { candidate_id: 1 })
    telemetry.track('decision', { candidate_id: 1, data: { action: 'skip' } })
    await vi.advanceTimersByTimeAsync(5000)
    expect(bodies).toEqual([])

    online = true
    await vi.advanceTimersByTimeAsync(30000)
    expect(bodies).toHaveLength(1)
    expect(bodies[0].client_session).toBe(telemetry.clientSession)
    expect(bodies[0].events.map((event) => [event.seq, event.event])).toEqual([[0, 'clip_shown'], [1, 'decision']])

    for (let i = 0; i < 20; i++) telemetry.track('detail_field')
    await vi.advanceTimersByTimeAsync(0)
    expect(bodies[1].events).toHaveLength(20)
    vi.useRealTimers()
  })

  it('is silent in tests unless enabled', async () => {
    const send = vi.fn(async () => true)
    const telemetry = createTriageTelemetry(send)
    telemetry.track('clip_shown')
    await telemetry.flush()
    expect(send).not.toHaveBeenCalled()
  })
})
