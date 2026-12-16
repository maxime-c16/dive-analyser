import React, { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import ForYou from './ForYou'
import type { ClipFeed } from '../components/clip-viewer/ClipViewer'

vi.mock('../contexts/AuthContext', () => ({
  // The actual provider creates a new refresh function on each render.
  useAuth: () => ({ user: { user_id: 7 }, refresh: async () => {} }),
}))
vi.mock('../components/clip-viewer/ClipViewer', () => ({
  default: ({ feed }: { feed: ClipFeed }) => <button onClick={feed.onMore}>More</button>,
}))

afterEach(() => { vi.unstubAllGlobals() })

it('keeps the first page and feedback alive across Strict Mode effect replay and auth refreshes', async () => {
  const events: unknown[] = []
  let delivered = 0
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/page')) {
      await Promise.resolve()
      if (init.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
      delivered++
      return { ok: true, json: async () => ({
        items: [{ attempt: { id: 21 }, impression_id: 'a'.repeat(32) }], next_cursor: null,
      }) }
    }
    if (url.endsWith('/events')) events.push(...JSON.parse(String(init.body)).events)
    return { ok: true }
  }))
  const app = () => <StrictMode><MemoryRouter><ForYou /></MemoryRouter></StrictMode>
  const view = render(app())
  await screen.findByRole('button', { name: 'More' })
  view.rerender(app())
  fireEvent.click(await screen.findByRole('button', { name: 'More' }))
  await waitFor(() => expect(events).toEqual([{ impression_id: 'a'.repeat(32), kind: 'more' }]))
  expect(delivered).toBe(1)
})
