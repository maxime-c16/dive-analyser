import { afterEach, describe, expect, it, vi } from 'vitest'
import { addRange, createWatchTracker, rangesLength } from './reelsWatch'

/** A stand-in element whose clock the test moves. */
function fakeVideo(duration = 4) {
  const video = document.createElement('video')
  let time = 0
  let paused = false
  let seeking = false
  Object.defineProperties(video, {
    duration: { configurable: true, get: () => duration },
    currentTime: { configurable: true, get: () => time, set: (value: number) => { time = value } },
    paused: { configurable: true, get: () => paused },
    seeking: { configurable: true, get: () => seeking },
    playbackRate: { configurable: true, writable: true, value: 1 },
  })
  return {
    video,
    play(to: number, step = 0.25) {
      while (time < to - 1e-9) {
        time = Math.min(to, time + step)
        video.dispatchEvent(new Event('timeupdate'))
      }
    },
    seek(to: number) {
      seeking = true
      time = to
      video.dispatchEvent(new Event('seeking'))
      seeking = false
      video.dispatchEvent(new Event('seeked'))
    },
    pause() { paused = true },
  }
}

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}

afterEach(() => setVisibility('visible'))

describe('watched ranges', () => {
  it('merges overlapping laps into distinct time', () => {
    let ranges = addRange([], 0, 2)
    ranges = addRange(ranges, 1, 3)
    ranges = addRange(ranges, 0, 3)
    expect(ranges).toEqual([[0, 3]])
    expect(rangesLength(addRange(ranges, 5, 6))).toBe(4)
  })
})

describe('watch tracker', () => {
  it('counts a view only once the clip plays forward', () => {
    const onView = vi.fn()
    const tracker = createWatchTracker({ onView })
    const clip = fakeVideo()
    tracker.attach(clip.video)
    expect(onView).not.toHaveBeenCalled()
    clip.play(0.5)
    expect(onView).toHaveBeenCalledTimes(1)
    expect(tracker.viewed).toBe(true)
  })

  it('ignores playback behind a sheet or in a hidden tab', () => {
    const onView = vi.fn()
    const onComplete = vi.fn()
    const tracker = createWatchTracker({ onView, onComplete })
    const clip = fakeVideo()
    tracker.attach(clip.video)
    tracker.setCovered(true)
    clip.play(4)
    tracker.setCovered(false)
    setVisibility('hidden')
    clip.seek(0)
    clip.play(4)
    expect(onView).not.toHaveBeenCalled()
    expect(onComplete).not.toHaveBeenCalled()
  })

  it('completes on distinct time watched, whatever the speed, and loops add nothing', () => {
    const onComplete = vi.fn()
    const tracker = createWatchTracker({ onComplete })
    const clip = fakeVideo(4)
    clip.video.playbackRate = 2
    tracker.attach(clip.video)
    clip.play(2, 0.5)
    // Automatic loop restart: the first half again.
    clip.seek(0.1)
    clip.play(2, 0.5)
    expect(onComplete).not.toHaveBeenCalled()
    clip.play(4, 0.5)
    expect(onComplete).toHaveBeenCalledTimes(1)
  })

  it('counts a deliberate rewind followed by watching as a replay', () => {
    let now = 1_000
    const onReplay = vi.fn()
    const tracker = createWatchTracker({ onReplay }, () => now)
    const clip = fakeVideo(6)
    tracker.attach(clip.video)
    clip.play(4)
    tracker.noteUserSeek(clip.video, 1)
    clip.seek(1)
    expect(onReplay).not.toHaveBeenCalled()
    clip.play(2.25)
    expect(onReplay).toHaveBeenCalledTimes(1)
    now += 10_000
  })

  it('never takes a loop restart for a replay', () => {
    const onReplay = vi.fn()
    const tracker = createWatchTracker({ onReplay })
    const clip = fakeVideo(3)
    tracker.attach(clip.video)
    clip.play(3)
    clip.seek(0.1)
    clip.play(3)
    expect(onReplay).not.toHaveBeenCalled()
  })

  it('stops listening to an element once detached or disposed', () => {
    const onView = vi.fn()
    const tracker = createWatchTracker({ onView })
    const clip = fakeVideo()
    tracker.attach(clip.video)
    tracker.attach(null)
    clip.play(2)
    tracker.attach(clip.video)
    tracker.dispose()
    clip.play(4)
    expect(onView).not.toHaveBeenCalled()
  })
})

describe('end of a lap', () => {
  it('knows a clip played to its end even when part of it was behind a sheet', () => {
    const onComplete = vi.fn()
    const tracker = createWatchTracker({ onComplete })
    const clip = fakeVideo(4)
    tracker.attach(clip.video)
    clip.play(1)
    tracker.setCovered(true)
    clip.play(3.5)
    tracker.setCovered(false)
    clip.play(3.75)
    expect(tracker.reachedEnd).toBe(false)
    clip.seek(0.1)
    expect(onComplete).not.toHaveBeenCalled()
    expect(tracker.reachedEnd).toBe(true)
  })

  it('does not take a scrub back to the start for the end of a lap', () => {
    const tracker = createWatchTracker({})
    const clip = fakeVideo(4)
    tracker.attach(clip.video)
    clip.play(3.75)
    tracker.noteUserSeek(clip.video, 0)
    clip.seek(0)
    expect(tracker.reachedEnd).toBe(false)
  })
})

it('credits the last foreground interval on native loop without calling it a replay', () => {
  const onComplete = vi.fn()
  const onReplay = vi.fn()
  const clip = fakeVideo(3)
  clip.video.currentTime = 0.15
  const tracker = createWatchTracker({ onComplete, onReplay })
  tracker.attach(clip.video)
  clip.play(2.6)
  expect(tracker.completed).toBe(false)
  clip.seek(0)
  expect(onComplete).toHaveBeenCalledTimes(1)
  expect(onReplay).not.toHaveBeenCalled()
  tracker.dispose()
})

it('does not credit a loop behind a sheet', () => {
  const clip = fakeVideo(3)
  const tracker = createWatchTracker({})
  tracker.attach(clip.video)
  clip.play(2.45)
  tracker.setCovered(true)
  clip.seek(0)
  expect(tracker.completed).toBe(false)
  tracker.dispose()
})

it('consumes seek intent before a native loop in the same seek window', () => {
  const onReplay = vi.fn()
  const tracker = createWatchTracker({ onReplay }, () => 1_000)
  const clip = fakeVideo(3)
  tracker.attach(clip.video)
  clip.play(1)
  tracker.noteUserSeek(clip.video, 2.4)
  clip.seek(2.4)
  clip.play(2.8)
  clip.seek(0)
  clip.play(1.25)
  expect(tracker.reachedEnd).toBe(true)
  expect(onReplay).not.toHaveBeenCalled()
  tracker.dispose()
})

it('does not count a forward seek after a previous lap as replay', () => {
  const onReplay = vi.fn()
  const clip = fakeVideo(10)
  const tracker = createWatchTracker({ onReplay })
  tracker.attach(clip.video)
  clip.play(9.75)
  clip.seek(0)
  clip.play(0.25)
  tracker.noteUserSeek(clip.video, 5.25)
  clip.seek(5.25)
  clip.play(6.5)
  expect(onReplay).not.toHaveBeenCalled()
  tracker.dispose()
})

it('does not count an abandoned rewind after skipping ahead again', () => {
  const onReplay = vi.fn()
  const clip = fakeVideo(10)
  const tracker = createWatchTracker({ onReplay })
  tracker.attach(clip.video)
  clip.play(8)
  tracker.noteUserSeek(clip.video, 1)
  clip.seek(1)
  tracker.noteUserSeek(clip.video, 4)
  clip.seek(4)
  clip.play(5.5)
  expect(onReplay).not.toHaveBeenCalled()
  tracker.dispose()
})

it('uses the origin of a scrub across multiple small position changes', () => {
  const onReplay = vi.fn()
  const clip = fakeVideo(10)
  const tracker = createWatchTracker({ onReplay })
  tracker.attach(clip.video)
  clip.play(4)
  for (const target of [3.75, 3.5, 3.25, 3]) {
    tracker.noteUserSeek(clip.video, target, 4)
    clip.seek(target)
  }
  clip.play(4.25)
  expect(onReplay).toHaveBeenCalledTimes(1)
  tracker.dispose()
})

it('retains rewind credit when the browser dispatches two seeks at one position', () => {
  const onReplay = vi.fn()
  const clip = fakeVideo(10)
  const tracker = createWatchTracker({ onReplay })
  tracker.attach(clip.video)
  clip.play(8)
  tracker.noteUserSeek(clip.video, 3.06, 8)
  clip.seek(3.06)
  clip.seek(3.06)
  clip.play(4.5)
  expect(onReplay).toHaveBeenCalledTimes(1)
  tracker.dispose()
})

it('only credits previously watched media after jumping back across an unwatched gap', () => {
  const onReplay = vi.fn()
  const clip = fakeVideo(12)
  const tracker = createWatchTracker({ onReplay })
  tracker.attach(clip.video)
  clip.play(1)
  tracker.noteUserSeek(clip.video, 9)
  clip.seek(9)
  clip.play(9.25)
  tracker.noteUserSeek(clip.video, 5)
  clip.seek(5)
  clip.play(6.25)
  expect(onReplay).not.toHaveBeenCalled()
  tracker.noteUserSeek(clip.video, 5)
  clip.seek(5)
  clip.play(6.25)
  expect(onReplay).toHaveBeenCalledTimes(1)
  tracker.dispose()
})
