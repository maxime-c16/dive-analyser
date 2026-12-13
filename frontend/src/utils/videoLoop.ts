// Seamless clip loops.
//
// Our encoded clips start their video track one or two frames after 0 (the
// encoder delay, with no edit list), while audio starts at 0. WebKit seeks to
// a time before the first video frame very slowly — about 0.5 s against
// ~0.1 s for a seek onto a frame — and iOS shows black meanwhile, because no
// frame exists there. Native `loop` seeks to exactly 0, so every lap flashed
// black. Loops therefore restart on the first frame actually presented, and
// the Library player does so one frame before the end, ahead of the native
// end-of-file handling.

/** Restart target when the first frame has not been seen: inside frame 1 of any of our renditions. */
export const LOOP_RESTART_FALLBACK_S = 0.1
/** Only a frame this close to 0 can be the track's first frame (not a resume point). */
const FIRST_FRAME_MAX_S = 0.25

const firstFrames = new WeakMap<HTMLVideoElement, { src: string; time: number }>()

/** Record a presented frame's media time; keeps the earliest near 0 per source. */
export function noteVideoFrame(video: HTMLVideoElement, mediaTime: number) {
  if (!(mediaTime >= 0) || mediaTime > FIRST_FRAME_MAX_S) return
  const src = video.currentSrc
  const known = firstFrames.get(video)
  if (!known || known.src !== src || mediaTime < known.time) firstFrames.set(video, { src, time: mediaTime })
}

/** Where a loop starting at `start` (element time) should seek: never before the first video frame. */
export function loopRestartTime(video: HTMLVideoElement, start = 0): number {
  const known = firstFrames.get(video)
  const first = known && known.src === video.currentSrc ? known.time : LOOP_RESTART_FALLBACK_S
  return Math.max(start, first)
}

/** Tracks frame spacing so "the last frame" can be recognized at any frame rate. */
export function frameStepTracker() {
  let last: number | null = null
  let step = 1 / 30
  return (mediaTime: number) => {
    if (last != null && mediaTime > last && mediaTime - last < 0.2) step = mediaTime - last
    last = mediaTime
    return step
  }
}

/** True when `mediaTime` is the file's last frame (within 1.5 frames of the end). */
export function atLastFrame(video: HTMLVideoElement, mediaTime: number, step: number): boolean {
  const duration = video.duration
  return Number.isFinite(duration) && duration > 1 && mediaTime >= duration - 1.5 * step
}

type FrameVideo = HTMLVideoElement & {
  requestVideoFrameCallback?: (cb: (now: number, meta: { mediaTime: number }) => void) => number
  cancelVideoFrameCallback?: (handle: number) => void
}

/** Frame callbacks run only this close to the end (and near the start, to see the first frame). */
const ARM_BEFORE_END_S = 0.6

/**
 * While `video.loop` is set, restart on the first frame when the last frame is
 * presented, instead of letting the native loop seek to 0. Frame callbacks are
 * armed by `timeupdate` only near the start and the end of the file. Without
 * frame callbacks the native loop stays in charge. Returns a disposer.
 */
export function installSeamlessLoop(video: HTMLVideoElement): () => void {
  const el = video as FrameVideo
  if (typeof el.requestVideoFrameCallback !== 'function') return () => {}
  const stepOf = frameStepTracker()
  let handle: number | undefined
  let active = true
  const nearEdge = (time: number) => {
    const duration = el.duration
    return Number.isFinite(duration) && duration > 1 && (time <= FIRST_FRAME_MAX_S || time >= duration - ARM_BEFORE_END_S)
  }
  const onFrame = (_now: number, meta: { mediaTime: number }) => {
    handle = undefined
    if (!active) return
    const time = meta.mediaTime
    const step = stepOf(time)
    noteVideoFrame(el, time)
    if (el.loop && !el.paused && !el.seeking && atLastFrame(el, time, step)) el.currentTime = loopRestartTime(el)
    if (nearEdge(time) || el.seeking) arm()
  }
  const arm = () => {
    if (active && handle === undefined) handle = el.requestVideoFrameCallback!(onFrame)
  }
  const onTime = () => { if (nearEdge(el.currentTime)) arm() }
  el.addEventListener('timeupdate', onTime)
  return () => {
    active = false
    el.removeEventListener('timeupdate', onTime)
    if (handle !== undefined) el.cancelVideoFrameCallback?.(handle)
  }
}
