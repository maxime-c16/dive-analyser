import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useSheetDrag } from './useSheetDrag'

function Sheet(props: Parameters<typeof useSheetDrag>[0]) {
  return <div data-testid="sheet" {...useSheetDrag(props)} />
}

// jsdom has no PointerEvent: a MouseEvent carrying a pointer id stands in.
class Pointer extends MouseEvent {
  pointerId: number
  constructor(type: string, init: PointerEventInit = {}) {
    super(type, init)
    this.pointerId = init.pointerId ?? 1
  }
}

let now = 0
beforeEach(() => {
  now = 0
  vi.stubGlobal('PointerEvent', Pointer)
  vi.spyOn(performance, 'now').mockImplementation(() => now)
  // The sheet's top edge is at y=400.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ top: 400, bottom: 800, left: 0, right: 390, width: 390, height: 400, x: 0, y: 400, toJSON: () => ({}) })
})
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

function drag(from: number, to: number, ms: number) {
  const sheet = screen.getByTestId('sheet')
  fireEvent.pointerDown(sheet, { pointerId: 1, button: 0, clientY: from })
  now += ms
  fireEvent.pointerMove(sheet, { pointerId: 1, clientY: to })
  fireEvent.pointerUp(sheet, { pointerId: 1, clientY: to })
  return sheet
}

it('closes on a long pull down from the top edge, and leaves no inline style behind', () => {
  const onClose = vi.fn()
  render(<Sheet onClose={onClose} />)
  const sheet = drag(410, 520, 400)
  expect(onClose).toHaveBeenCalledTimes(1)
  expect(sheet.style.transform).toBe('')
  expect(sheet).not.toHaveClass('is-dragging')
})

it('closes on a short fast flick, but a short slow pull settles back', () => {
  const onClose = vi.fn()
  render(<Sheet onClose={onClose} />)
  drag(410, 460, 400)
  expect(onClose).not.toHaveBeenCalled()
  drag(410, 460, 50)
  expect(onClose).toHaveBeenCalledTimes(1)
})

it('ignores a press below the grab zone or above the sheet', () => {
  const onClose = vi.fn()
  render(<Sheet onClose={onClose} />)
  drag(500, 700, 100)
  drag(380, 600, 100)
  expect(onClose).not.toHaveBeenCalled()
})

it('expands on a pull up, and a pull down from full height only returns to rest', () => {
  const onClose = vi.fn()
  const onExpandedChange = vi.fn()
  const { rerender } = render(<Sheet onClose={onClose} onExpandedChange={onExpandedChange} heights={{ rest: 60, expanded: 92 }} />)
  drag(410, 340, 300)
  expect(onExpandedChange).toHaveBeenLastCalledWith(true)
  rerender(<Sheet onClose={onClose} expanded onExpandedChange={onExpandedChange} heights={{ rest: 60, expanded: 92 }} />)
  drag(410, 520, 400)
  expect(onExpandedChange).toHaveBeenLastCalledWith(false)
  expect(onClose).not.toHaveBeenCalled()
})

it('a tap (under 6px of movement) is not a drag', () => {
  const onClose = vi.fn()
  render(<Sheet onClose={onClose} />)
  const sheet = drag(410, 414, 10)
  expect(onClose).not.toHaveBeenCalled()
  expect(sheet).not.toHaveClass('is-dragging')
})
