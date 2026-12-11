import { useCallback, useEffect, useRef, useState } from 'react'

export type VideoZoom = { scale: number; x: number; y: number }

const IDENTITY: VideoZoom = { scale: 1, x: 0, y: 0 }
const MAX_SCALE = 4
const PAN_SLOP_PX = 6

/**
 * Pinch to zoom inside a video frame without resizing it; one finger pans
 * while zoomed. The frame keeps its size; only the picture is magnified, so
 * far boards and the back of the pool can be checked on a phone.
 *
 * `coveredBottom` reports how many pixels of the frame's bottom sit under
 * controls drawn over the video. A zoomed picture can be pushed up past them
 * (overflowing the top), so the bottom of the shot is never stuck behind them.
 */
export function useVideoPinchZoom(frame: HTMLElement | null, coveredBottom?: () => number) {
  const [zoom, setZoom] = useState<VideoZoom>(IDENTITY)
  const zoomRef = useRef(zoom)
  zoomRef.current = zoom
  const coveredRef = useRef(coveredBottom)
  coveredRef.current = coveredBottom

  const reset = useCallback(() => setZoom(IDENTITY), [])

  useEffect(() => {
    if (!frame) return
    let pinch: { distance: number; midX: number; midY: number; start: VideoZoom } | null = null
    let pan: { x: number; y: number; start: VideoZoom; moved: boolean } | null = null
    let swallowClick = false

    const clamp = (next: VideoZoom): VideoZoom => {
      const scale = Math.min(MAX_SCALE, Math.max(1, next.scale))
      if (scale <= 1.01) return IDENTITY
      const { width, height } = frame.getBoundingClientRect()
      const covered = Math.max(0, coveredRef.current?.() ?? 0)
      return {
        scale,
        x: Math.min(0, Math.max(width - width * scale, next.x)),
        y: Math.min(0, Math.max(height - height * scale - covered, next.y)),
      }
    }
    const local = (touch: Touch) => {
      const rect = frame.getBoundingClientRect()
      return { x: touch.clientX - rect.left, y: touch.clientY - rect.top }
    }
    const twoFingers = (touches: TouchList) => {
      const a = local(touches[0])
      const b = local(touches[1])
      return { distance: Math.hypot(a.x - b.x, a.y - b.y) || 1, midX: (a.x + b.x) / 2, midY: (a.y + b.y) / 2 }
    }

    const onStart = (event: TouchEvent) => {
      if (event.touches.length === 2) {
        event.preventDefault()
        pan = null
        pinch = { ...twoFingers(event.touches), start: zoomRef.current }
      } else if (event.touches.length === 1 && zoomRef.current.scale > 1) {
        const point = local(event.touches[0])
        pan = { ...point, start: zoomRef.current, moved: false }
      }
    }
    const onMove = (event: TouchEvent) => {
      if (pinch && event.touches.length === 2) {
        event.preventDefault()
        const now = twoFingers(event.touches)
        const scale = pinch.start.scale * (now.distance / pinch.distance)
        // Keep the picture point under the first midpoint under the fingers.
        const contentX = (pinch.midX - pinch.start.x) / pinch.start.scale
        const contentY = (pinch.midY - pinch.start.y) / pinch.start.scale
        setZoom(clamp({ scale, x: now.midX - contentX * scale, y: now.midY - contentY * scale }))
        swallowClick = true
      } else if (pan && event.touches.length === 1) {
        const point = local(event.touches[0])
        const dx = point.x - pan.x
        const dy = point.y - pan.y
        if (!pan.moved && Math.hypot(dx, dy) < PAN_SLOP_PX) return
        event.preventDefault()
        pan.moved = true
        swallowClick = true
        setZoom(clamp({ scale: pan.start.scale, x: pan.start.x + dx, y: pan.start.y + dy }))
      }
    }
    const onEnd = (event: TouchEvent) => {
      if (event.touches.length < 2) pinch = null
      if (event.touches.length === 0) pan = null
    }
    // A pinch or pan must not also toggle playback.
    const onClick = (event: MouseEvent) => {
      if (!swallowClick) return
      swallowClick = false
      event.stopPropagation()
      event.preventDefault()
    }
    const onPointerDown = () => { if (!pinch && !pan) swallowClick = false }
    // iOS Safari page zoom.
    const onGesture = (event: Event) => event.preventDefault()

    frame.addEventListener('touchstart', onStart, { passive: false })
    frame.addEventListener('touchmove', onMove, { passive: false })
    frame.addEventListener('touchend', onEnd)
    frame.addEventListener('touchcancel', onEnd)
    frame.addEventListener('click', onClick, true)
    frame.addEventListener('pointerdown', onPointerDown, true)
    frame.addEventListener('gesturestart', onGesture)
    frame.addEventListener('gesturechange', onGesture)
    return () => {
      frame.removeEventListener('touchstart', onStart)
      frame.removeEventListener('touchmove', onMove)
      frame.removeEventListener('touchend', onEnd)
      frame.removeEventListener('touchcancel', onEnd)
      frame.removeEventListener('click', onClick, true)
      frame.removeEventListener('pointerdown', onPointerDown, true)
      frame.removeEventListener('gesturestart', onGesture)
      frame.removeEventListener('gesturechange', onGesture)
    }
  }, [frame])

  return { zoom, reset }
}
