import React, { useEffect } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, onTestFinished, vi } from 'vitest'
import ClipViewer, { type ClipFeed } from './ClipViewer'
import type { Attempt } from '../../utils/attemptPresentation'

vi.mock('../../services/api', () => ({ api: { get: vi.fn().mockResolvedValue({ data: { liked: false, like_count: 0, comment_count: 0 } }), put: vi.fn(), post: vi.fn() } }))

const presented = document.createElement('video')
vi.mock('../DiveVideoPlayer', () => ({
  default: (props: { onLike?: () => void; onPresentedVideo?: (video: HTMLVideoElement | null) => void }) => {
    useEffect(() => {
      props.onPresentedVideo?.(presented)
      return () => props.onPresentedVideo?.(null)
    }, []) // eslint-disable-line react-hooks/exhaustive-deps
    return <button type="button" aria-label="Test double tap" onClick={() => props.onLike?.()} />
  },
}))

import { api } from '../../services/api'
beforeEach(() => { vi.mocked(api.get).mockResolvedValue({ data: { liked: false, like_count: 0, comment_count: 0 } }) })

const clip = (id: number) => ({
  id, dive_code: '105B', performance: 'G', height: '3m', dive_datetime: '2026-12-01T10:00:00',
  is_lineup: false, is_sync: false, platform_type: 'springboard', position: 'B', video_uuid: `uuid-${id}`,
  raw_caption: '105B', diver_id: 1,
}) as unknown as Attempt
const clips = [clip(1), clip(2)]

function phone() {
  const descriptor = Object.getOwnPropertyDescriptor(window, 'matchMedia')
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: query.includes('max-width: 599px'), media: query, onchange: null,
      addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent() { return false },
    }),
  })
  onTestFinished(() => {
    if (descriptor) Object.defineProperty(window, 'matchMedia', descriptor)
    else delete (window as { matchMedia?: unknown }).matchMedia
  })
}

function feed(overrides: Partial<ClipFeed> = {}): ClipFeed {
  return {
    title: 'For You', more: false, onMore: vi.fn(), onHide: vi.fn(),
    onVideo: vi.fn(), onCoveredChange: vi.fn(), onSocial: vi.fn(), status: null, ...overrides,
  }
}

function open(props: { feed?: ClipFeed } = {}) {
  return render(
    <MemoryRouter>
      <ClipViewer attempt={clips[0]} attempts={clips} onClose={() => {}} onMove={() => {}} playbackRate={1} onPlaybackRateChange={() => {}} {...props} />
    </MemoryRouter>,
  )
}

it('names the feed instead of a position and shows its status', () => {
  open({ feed: feed({ status: <span>You’re all caught up.</span> }) })
  const viewer = screen.getByTestId('clip-viewer')
  expect(within(viewer).getByText('For You')).toBeInTheDocument()
  expect(within(viewer).queryByText('1 of 2')).not.toBeInTheDocument()
  expect(within(viewer).getAllByRole('status').some(node => node.textContent === 'You’re all caught up.')).toBe(true)
})

it('offers more like this and hide next to the dive on larger screens', () => {
  const controls = feed({ more: true })
  open({ feed: controls })
  const more = screen.getByRole('button', { name: 'More like this' })
  expect(more).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'Hide this dive' }))
  expect(controls.onHide).toHaveBeenCalledTimes(1)
})

it('puts the feed choices first in the phone “more” sheet and reports it covering the clip', () => {
  phone()
  const controls = feed()
  open({ feed: controls })
  expect(controls.onCoveredChange).toHaveBeenLastCalledWith(false)
  fireEvent.click(screen.getByRole('button', { name: 'More options' }))
  expect(controls.onCoveredChange).toHaveBeenLastCalledWith(true)
  const sheet = screen.getByRole('dialog', { name: 'More options' })
  fireEvent.click(within(sheet).getByRole('button', { name: 'More like this' }))
  expect(controls.onMore).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('dialog', { name: 'More options' })).not.toBeInTheDocument()
  expect(controls.onCoveredChange).toHaveBeenLastCalledWith(false)
})

it('hands the presented video and positive social actions to the feed', async () => {
  vi.mocked(api.put).mockResolvedValueOnce({ data: { liked: true } })
  const controls = feed()
  open({ feed: controls })
  expect(controls.onVideo).toHaveBeenCalledWith(1, presented)
  await act(async () => {})
  const tap = screen.getByRole('button', { name: 'Test double tap' })
  fireEvent.click(tap)
  await waitFor(() => expect(controls.onSocial).toHaveBeenCalledWith(1))
  fireEvent.click(tap)
  expect(controls.onSocial).toHaveBeenCalledTimes(1)
})

it('does not learn from a rejected like', async () => {
  vi.mocked(api.put).mockRejectedValueOnce(new Error('offline'))
  const controls = feed()
  open({ feed: controls })
  await act(async () => {})
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Test double tap' })) })
  expect(controls.onSocial).not.toHaveBeenCalled()
})

it('adds nothing to other viewing contexts', () => {
  open()
  expect(screen.queryByRole('button', { name: 'More like this' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Hide this dive' })).not.toBeInTheDocument()
  expect(screen.queryByText('For You')).not.toBeInTheDocument()
})
