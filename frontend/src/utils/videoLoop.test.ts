import { describe, expect, it } from 'vitest'
import { LOOP_RESTART_FALLBACK_S, atLastFrame, frameStepTracker, installSeamlessLoop, loopRestartTime, noteVideoFrame } from './videoLoop'

type FrameCallback = (now: number, meta: { mediaTime: number }) => void

function fakeVideo(opts: { src?: string; duration?: number; loop?: boolean; frames?: boolean } = {}) {
  const video = document.createElement('video')
  let callback: FrameCallback | null = null
  let cancelled = 0
  const state = { currentSrc: opts.src ?? 'https://media.test/a.mp4', duration: opts.duration ?? 12.55, paused: false, seeking: false, time: 0, seeks: [] as number[] }
  Object.defineProperty(video, 'currentSrc', { get: () => state.currentSrc })
  Object.defineProperty(video, 'duration', { get: () => state.duration })
  Object.defineProperty(video, 'paused', { get: () => state.paused })
  Object.defineProperty(video, 'seeking', { get: () => state.seeking })
  Object.defineProperty(video, 'currentTime', { get: () => state.time, set: (t: number) => { state.seeks.push(t) } })
  video.loop = opts.loop ?? true
  if (opts.frames !== false) {
    Object.assign(video, {
      requestVideoFrameCallback: (cb: FrameCallback) => { callback = cb; return 1 },
      cancelVideoFrameCallback: () => { cancelled++; callback = null },
    })
  }
  const present = (mediaTime: number) => { const cb = callback; callback = null; cb?.(0, { mediaTime }) }
  return { video, state, present, cancelled: () => cancelled }
}

describe('loopRestartTime', () => {
  it('restarts on the first presented frame, never at 0', () => {
    const { video } = fakeVideo()
    expect(loopRestartTime(video)).toBe(LOOP_RESTART_FALLBACK_S)
    noteVideoFrame(video, 0.05)
    noteVideoFrame(video, 0.0333)
    noteVideoFrame(video, 0.2)
    expect(loopRestartTime(video)).toBeCloseTo(0.0333)
    // A later loop start wins over the first frame.
    expect(loopRestartTime(video, 3)).toBe(3)
  })

  it('ignores resume points and forgets the frame when the source changes', () => {
    const { video, state } = fakeVideo()
    noteVideoFrame(video, 4.2)
    expect(loopRestartTime(video)).toBe(LOOP_RESTART_FALLBACK_S)
    noteVideoFrame(video, 0.0333)
    state.currentSrc = 'https://media.test/b.mp4'
    expect(loopRestartTime(video)).toBe(LOOP_RESTART_FALLBACK_S)
  })
})

describe('atLastFrame', () => {
  it('recognizes the last frame at the measured frame rate', () => {
    const { video } = fakeVideo({ duration: 12.55 })
    const step = frameStepTracker()
    step(12.5)
    const s = step(12.5167)
    expect(atLastFrame(video, 12.5167, s)).toBe(false)
    expect(atLastFrame(video, 12.5333, s)).toBe(true)
  })
})

describe('installSeamlessLoop', () => {
  it('seeks to the first frame when the last frame is presented', () => {
    const { video, state, present } = fakeVideo({ duration: 1.55 })
    installSeamlessLoop(video)
    for (let t = 0.0333; t < 1.5; t += 1 / 60) {
      video.dispatchEvent(new Event('timeupdate'))
      present(t)
    }
    expect(state.seeks).toEqual([])
    present(1.5333)
    expect(state.seeks).toHaveLength(1)
    expect(state.seeks[0]).toBeCloseTo(0.0333)
  })

  it('leaves paused, seeking and non-looping elements alone', () => {
    const { video, state, present } = fakeVideo({ duration: 1.55 })
    installSeamlessLoop(video)
    video.dispatchEvent(new Event('timeupdate'))
    present(1.4833)
    present(1.5)
    state.paused = true
    present(1.5333)
    state.paused = false
    state.seeking = true
    present(1.5333)
    state.seeking = false
    video.loop = false
    present(1.5333)
    expect(state.seeks).toEqual([])
  })

  it('only watches frames near the start and the end of the file', () => {
    const { video, state, present } = fakeVideo({ duration: 12.55 })
    const requests: number[] = []
    const request = (video as unknown as { requestVideoFrameCallback: (cb: FrameCallback) => number }).requestVideoFrameCallback
    ;(video as unknown as { requestVideoFrameCallback: (cb: FrameCallback) => number }).requestVideoFrameCallback = (cb) => { requests.push(1); return request(cb) }
    installSeamlessLoop(video)
    video.dispatchEvent(new Event('timeupdate'))
    present(0.0333)
    present(0.3)
    expect(requests).toHaveLength(2)
    state.time = 6
    video.dispatchEvent(new Event('timeupdate'))
    expect(requests).toHaveLength(2)
    state.time = 12.1
    video.dispatchEvent(new Event('timeupdate'))
    expect(requests).toHaveLength(3)
    for (const t of [12.4833, 12.5, 12.5167]) present(t)
    expect(state.seeks).toEqual([])
    present(12.5333)
    expect(state.seeks).toHaveLength(1)
    expect(state.seeks[0]).toBeCloseTo(0.0333)
  })

  it('stops on dispose and keeps the native loop without frame callbacks', () => {
    const tracked = fakeVideo()
    const stop = installSeamlessLoop(tracked.video)
    tracked.video.dispatchEvent(new Event('timeupdate'))
    stop()
    expect(tracked.cancelled()).toBe(1)
    const plain = fakeVideo({ frames: false })
    expect(() => installSeamlessLoop(plain.video)()).not.toThrow()
    expect(plain.video.loop).toBe(true)
  })
})
