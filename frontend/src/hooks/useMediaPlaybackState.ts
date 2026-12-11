import { useEffect, useState, type RefObject } from 'react'

/**
 * What a <video> element is actually doing, so a control never guesses from
 * `paused` alone:
 * - `loading`: asked to play, no frame has played yet.
 * - `buffering`: was playing, now waiting for data (frozen frame).
 * - `playing` / `paused`: a tap on the control does what its icon says.
 * - `failed`: the element reported a media error. The owner offers the retry.
 */
export type MediaPlaybackState = 'loading' | 'buffering' | 'playing' | 'paused' | 'failed'

/** Short waits (a seek inside the buffer) stay invisible. */
export const MEDIA_WAIT_REVEAL_MS = 400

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
    // `waiting` is the only reliable stall signal: readyState can stay at
    // HAVE_FUTURE_DATA in WebKit while the frame is frozen. It clears on the
    // next `playing`, a pause, a new source, or time moving again.
    let waiting = false
    let played = false
    let lastTime = video.currentTime
    const read = (): MediaPlaybackState => {
      if (video.error) return 'failed'
      if (video.paused || video.ended) return 'paused'
      if (waiting || video.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) return played ? 'buffering' : 'loading'
      return played ? 'playing' : 'loading'
    }
    const onEvent = (event: Event) => {
      switch (event.type) {
        case 'loadstart':
        case 'emptied':
          waiting = false
          played = false
          break
        case 'waiting':
          waiting = true
          break
        case 'playing':
          waiting = false
          played = true
          break
        case 'pause':
        case 'ended':
          waiting = false
          break
        case 'timeupdate':
          // Some WebKit builds resume after a stall without a `playing` event.
          if (!video.paused && !video.seeking && video.currentTime !== lastTime) {
            waiting = false
            played = true
          }
          break
      }
      lastTime = video.currentTime
      setState(read())
    }
    EVENTS.forEach((name) => video.addEventListener(name, onEvent))
    if (!video.paused && video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA && video.currentTime > 0) played = true
    setState(read())
    return () => EVENTS.forEach((name) => video.removeEventListener(name, onEvent))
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
