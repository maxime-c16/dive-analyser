import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import ClipMoreSheet from './ClipMoreSheet'

function setup(playbackRate = 1) {
  const props = {
    onClose: vi.fn(), onOpenDetails: vi.fn(), onOpenEvaluation: vi.fn(), playbackRate,
    onPlaybackRateChange: vi.fn(), qualityRef: vi.fn(), onFullscreen: vi.fn(), autoScroll: false, onAutoScrollChange: vi.fn(),
  }
  render(<ClipMoreSheet {...props} />)
  return props
}

it('opens Playback, sets the speed and auto-scroll, and goes back to the menu', () => {
  const props = setup()
  fireEvent.click(screen.getByRole('button', { name: 'Playback' }))
  expect(screen.getByRole('dialog', { name: 'Playback' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '0.25×' }))
  expect(props.onPlaybackRateChange).toHaveBeenCalledWith(0.25)
  fireEvent.click(screen.getByRole('switch', { name: 'Auto scroll' }))
  expect(props.onAutoScrollChange).toHaveBeenCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: 'Back' }))
  expect(screen.getByRole('button', { name: 'Dive details' })).toBeInTheDocument()
})

it('keeps a speed chosen in the studio visible as picked', () => {
  setup(0.75)
  fireEvent.click(screen.getByRole('button', { name: 'Playback' }))
  expect(screen.getByRole('button', { name: '0.75×' })).toHaveAttribute('aria-pressed', 'true')
})

it('closes when dragged down from its handle', () => {
  // jsdom has no PointerEvent: a MouseEvent carries the coordinates.
  vi.stubGlobal('PointerEvent', class extends MouseEvent {
    pointerId: number
    constructor(type: string, init: PointerEventInit = {}) { super(type, init); this.pointerId = init.pointerId ?? 1 }
  })
  const props = setup()
  const sheet = screen.getByRole('dialog')
  sheet.getBoundingClientRect = () => ({ top: 400, left: 0, right: 393, bottom: 852, width: 393, height: 452, x: 0, y: 400, toJSON() {} })
  fireEvent.pointerDown(sheet, { pointerId: 1, clientY: 410, button: 0 })
  fireEvent.pointerMove(sheet, { pointerId: 1, clientY: 470 })
  fireEvent.pointerMove(sheet, { pointerId: 1, clientY: 560 })
  fireEvent.pointerUp(sheet, { pointerId: 1, clientY: 560 })
  expect(props.onClose).toHaveBeenCalled()
  vi.unstubAllGlobals()
})
