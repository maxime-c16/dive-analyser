/**
 * What one shown clip of the For You feed tells us, measured on the element
 * that is actually on screen (the player hands it over once its first frame
 * is presented: preloads and neighbor posters never get here).
 *
 * - view: the clip plays forward in the foreground (visible tab, no sheet,
 *   tray or share menu over it). A clip that never starts is a playback
 *   issue, not an opinion.
 * - complete: most of the clip's distinct media time was watched in the
 *   foreground. Speed (2×, slow motion) and automatic loops do not change the
 *   fraction, and time behind a sheet does not count.
 * - replay: a deliberate seek back across what was already watched (scrub,
 *   arrow keys), followed by more watching. Loop restarts and the player's
 *   own source swaps are not user seeks.
 */

export const COMPLETE_FRACTION = 0.85
/** Watching after a rewind before it counts as a replay (media seconds). */
export const REPLAY_WATCH_S = 1
/** A user seek is one that follows a scrub or arrow key within this window. */
export const USER_SEEK_WINDOW_MS = 1_500
/** A forward step longer than this between two time updates is a jump, not playback. */
const MAX_STEP_S = 1.5
/** A seek back must cross this much watched time to be a rewind. */
const REWIND_MIN_S = 0.75
/** A jump from this close to the end to this close to the start is a loop. */
const LOOP_EDGE_S = 0.75

export type WatchCallbacks = {
  onView?: () => void
  onComplete?: () => void
  onReplay?: () => void
}

/** Distinct watched ranges [start, end) in media seconds. */
export function addRange(ranges: Array<[number, number]>, start: number, end: number): Array<[number, number]> {
  if (!(end > start)) return ranges
  const merged: Array<[number, number]> = []
  let next: [number, number] = [start, end]
  for (const range of [...ranges].sort((a, b) => a[0] - b[0])) {
    if (range[1] < next[0] || range[0] > next[1]) merged.push(range)
    else next = [Math.min(range[0], next[0]), Math.max(range[1], next[1])]
  }
  merged.push(next)
  return merged.sort((a, b) => a[0] - b[0])
}

export function rangesLength(ranges: Array<[number, number]>): number {
  return ranges.reduce((sum, [start, end]) => sum + (end - start), 0)
}

export function createWatchTracker(callbacks: WatchCallbacks, now: () => number = Date.now) {
  let video: HTMLVideoElement | null = null
  let covered = false
  let last: number | null = null
  let furthest = 0
  let ranges: Array<[number, number]> = []
  let viewed = false
  let completed = false
  let replayed = false
  let reachedEnd = false
  let knownLength: number | null = null
  let replayRanges: Array<[number, number]> | null = null
  let afterRewind = 0
  let userSeek: { source: number; target: number; until: number } | null = null
  let disposed = false

  const foreground = () =>
    !covered && (typeof document === 'undefined' || document.visibilityState !== 'hidden')

  const duration = () => {
    const value = video?.duration
    return value && Number.isFinite(value) && value > 0 ? value : null
  }

  const checkComplete = () => {
    const length = duration()
    if (!length) return
    knownLength = length
    if (completed) return
    if (rangesLength(ranges) >= length * COMPLETE_FRACTION) {
      completed = true
      callbacks.onComplete?.()
    }
  }

  const onTime = () => {
    if (!video || disposed) return
    const time = video.currentTime
    const previous = last
    last = time
    if (previous === null || video.seeking || video.paused) return
    const step = time - previous
    if (!(step > 0) || step > MAX_STEP_S * Math.max(1, video.playbackRate || 1)) return
    if (!foreground()) return
    if (!viewed) {
      viewed = true
      callbacks.onView?.()
    }
    ranges = addRange(ranges, previous, time)
    furthest = Math.max(furthest, time)
    if (replayRanges && !replayed) {
      for (const [start, end] of replayRanges) {
        afterRewind += Math.max(0, Math.min(time, end) - Math.max(previous, start))
      }
      if (afterRewind >= REPLAY_WATCH_S) {
        replayed = true
        callbacks.onReplay?.()
      }
    }
    checkComplete()
  }

  const onSeeking = () => {
    if (!video || disposed) return
    const target = video.currentTime
    const seek = userSeek
    const deliberate = seek !== null && now() <= seek.until && Math.abs(target - seek.target) < .1
    userSeek = null
    // Browsers can coalesce a scrub's queued seeking events at the same
    // position. That is one movement, so keep its pending replay credit.
    if (!deliberate && last === target) return
    // A seek interrupts the pending replay. Use where the control began,
    // since the furthest watched frame may be from an earlier lap.
    replayRanges = deliberate && foreground() && viewed && target < Math.min(seek.source, furthest) - REWIND_MIN_S
      ? ranges : null
    afterRewind = 0
    // The player's own loop restart: this lap reached the end.
    const length = duration()
    if (!deliberate && viewed && length && last !== null && last >= length - LOOP_EDGE_S && target <= LOOP_EDGE_S) {
      reachedEnd = true
      // Native looping skips "ended". Include the final partial tick.
      if (foreground()) {
        ranges = addRange(ranges, last, length)
        checkComplete()
      }
    }
    // A loop or swap restarts the count from the new position.
    last = target
  }

  const onEnded = () => {
    if (!video || disposed) return
    if (viewed) reachedEnd = true
    // The last frame of a clip watched to its end in the foreground.
    const length = duration()
    if (length && last !== null && foreground()) ranges = addRange(ranges, last, length)
    checkComplete()
  }

  const onVisibility = () => {
    // Coming back to the tab must not count the gap as playback.
    last = video ? video.currentTime : null
  }

  const unbind = () => {
    if (!video) return
    video.removeEventListener('timeupdate', onTime)
    video.removeEventListener('seeking', onSeeking)
    video.removeEventListener('ended', onEnded)
    video = null
  }

  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisibility)

  return {
    /** The presented element of this clip, or null when it goes away. */
    attach(next: HTMLVideoElement | null) {
      if (disposed || next === video) return
      unbind()
      userSeek = null
      replayRanges = null
      afterRewind = 0
      video = next
      last = next ? next.currentTime : null
      if (!next) return
      next.addEventListener('timeupdate', onTime)
      next.addEventListener('seeking', onSeeking)
      next.addEventListener('ended', onEnded)
    },
    /** A sheet, tray or menu covers the clip. */
    setCovered(value: boolean) {
      covered = value
      if (video) last = video.currentTime
    },
    /** The member is scrubbing or stepping through this clip. */
    noteUserSeek(element: HTMLVideoElement, target: number, source = element.currentTime) {
      if (video === element) userSeek = { source, target, until: now() + USER_SEEK_WINDOW_MS }
    },
    get viewed() { return viewed },
    get completed() { return completed },
    // A diver may swipe after the water entry, well before the recording
    // ends. Only an early departure is reliable negative evidence.
    get earlyExit() {
      return viewed && !completed && !reachedEnd && knownLength !== null
        && rangesLength(ranges) < Math.min(knownLength / 2, 1.5)
    },
    /** The clip played to its end at least once (loop or auto-scroll), seen or not. */
    get reachedEnd() { return reachedEnd },
    dispose() {
      disposed = true
      unbind()
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisibility)
    },
  }
}

export type WatchTracker = ReturnType<typeof createWatchTracker>
