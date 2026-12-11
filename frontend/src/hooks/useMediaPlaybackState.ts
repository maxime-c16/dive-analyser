import { useEffect, useState, type RefObject } from 'react'

/**
 * What a <video> element is actually doing, so a control never guesses from
 * `paused` alone:
 * - `loading`: asked to play, no frame has played yet (or the owner is
 *   reloading the source to recover).
 * - `buffering`: was playing, now the clock is not moving.
 * - `playing` / `paused`: a tap on the control does what its icon says.
 * - `failed`: the element reported a media error. The owner offers the retry.
 */
export type MediaPlaybackState = 'loading' | 'buffering' | 'playing' | 'paused' | 'failed'

/** Short waits (a seek inside the buffer) stay invisible. */
export const MEDIA_WAIT_REVEAL_MS = 400
/** A clock that has not moved for this long while asked to play is a stall. */
export const MEDIA_STALL_MS = 700
const WATCHDOG_MS = 250
/**
 * After a reload the owner resumes on its own. If the element is ready but
 * still paused this long after, that resume was refused (autoplay policy):
 * the play intent is dropped so ▶ comes back for the viewer's own tap.
 */
export const MEDIA_RESUME_GRACE_MS = 1000

const EVENTS = [
  'loadstart', 'emptied', 'loadeddata', 'canplay', 'canplaythrough', 'play', 'playing', 'pause',
  'waiting', 'seeking', 'seeked', 'timeupdate', 'ended', 'error',
] as const

export function useMediaPlaybackState(videoRef: RefObject<HTMLVideoElement | null>) {
  const [state, setState] = useState<MediaPlaybackState>('paused')
  const [waitVisible, setWaitVisible] = useState(false)

  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    // Events alone are not trusted: WebKit can fire `playing` and then freeze
    // without `waiting`, with readyState still at HAVE_FUTURE_DATA. Only a
    // clock that moves proves playback; a watchdog re-reads it while playing.
    let waiting = false
    // A source reload (`load()` during recovery) flips `paused` without a
    // `pause` event. The viewer's wish to play survives it until a real pause.
    let wantsPlay = !video.paused
    let played = !video.paused && (video.played?.length > 0 || video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA)
    let lastTime = video.currentTime
    let movedAt = Date.now()
    let watchdog: ReturnType<typeof setInterval> | undefined
    let resumeGrace: ReturnType<typeof setTimeout> | undefined
    const clearResumeGrace = () => { if (resumeGrace) { clearTimeout(resumeGrace); resumeGrace = undefined } }

    const read = (): MediaPlaybackState => {
      if (video.error) return 'failed'
      if (video.paused) return wantsPlay && !video.ended ? (played ? 'buffering' : 'loading') : 'paused'
      const stalled = waiting || video.seeking || Date.now() - movedAt >= MEDIA_STALL_MS
      if (!played) return 'loading'
      return stalled ? 'buffering' : 'playing'
    }
    const update = () => {
      const time = video.currentTime
      if (time !== lastTime) {
        lastTime = time
        if (!video.paused && !video.seeking) {
          movedAt = Date.now()
          waiting = false
          played = true
        }
      }
      // Ready, paused, and still "wanting" play: give the owner's resume a
      // short grace, then hand control back to the viewer.
      const pendingResume = wantsPlay && video.paused && !video.error && video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA
      if (!pendingResume) clearResumeGrace()
      else if (!resumeGrace) {
        resumeGrace = setTimeout(() => {
          resumeGrace = undefined
          if (video.paused && video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) wantsPlay = false
          update()
        }, MEDIA_RESUME_GRACE_MS)
      }
      setState(read())
      const running = !video.paused && !video.error
      if (running && !watchdog) watchdog = setInterval(update, WATCHDOG_MS)
      if (!running && watchdog) { clearInterval(watchdog); watchdog = undefined }
    }
    const onEvent = (event: Event) => {
      switch (event.type) {
        case 'loadstart':
        case 'emptied':
          waiting = false
          played = false
          lastTime = video.currentTime
          break
        case 'play':
          wantsPlay = true
          // Resuming must be proven by the clock, not by the event.
          movedAt = Date.now()
          break
        case 'playing':
          waiting = false
          movedAt = Date.now()
          break
        case 'waiting':
          waiting = true
          break
        case 'seeked':
          movedAt = Date.now()
          lastTime = video.currentTime
          break
        case 'pause':
        case 'ended':
          // A failed load can fire `pause` before its error is handled; the
          // owner then reloads and resumes, so that pause is not the viewer's.
          if (event.type === 'ended' || !video.error) wantsPlay = false
          waiting = false
          break
      }
      update()
    }
    EVENTS.forEach((name) => video.addEventListener(name, onEvent))
    update()
    return () => {
      if (watchdog) clearInterval(watchdog)
      clearResumeGrace()
      EVENTS.forEach((name) => video.removeEventListener(name, onEvent))
    }
  }, [videoRef])

  const waitingForData = state === 'loading' || state === 'buffering'
  useEffect(() => {
    if (!waitingForData) {
      setWaitVisible(false)
      return
    }
    const timer = setTimeout(() => setWaitVisible(true), MEDIA_WAIT_REVEAL_MS)
    return () => clearTimeout(timer)
  }, [waitingForData])

  return { state, waitVisible: waitingForData && waitVisible }
}
