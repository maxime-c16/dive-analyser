import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import AdminRecap, { shiftMonth } from './AdminRecap'

const actors = (count: number, people: number) => ({ count, people, top_share: people ? 0.9 : 0 })
const figures = (month: string, clips: number) => ({
  month: `${month}-01`,
  members: { accounts: 13, new: 1, active: 3, weekly_active: [1, 3, 2, 0], dormant: ['Sam'] },
  content: { clips, triaged: 4, synchro_reviewed: 2, moments: 9, moment_kinds: { first_dive: 7, first_perfect: 2 } },
  social: { reactions: actors(30, 2), likes: actors(67, 1), comments: actors(0, 0), messages: actors(0, 0) },
  emails: { by_kind: { club: { sent: 5, failed: 1 } }, returned_48h: 0.4 },
  for_you: { visits: 20, watched_per_visit: 6, hides: 1 },
})

afterEach(() => { vi.unstubAllGlobals() })

it('shows the month next to the one before and moves month by month', async () => {
  const fetchMock = vi.fn(async (url: string) => {
    const month = new URL(url, 'http://x').searchParams.get('month') ?? '2026-11'
    return new Response(JSON.stringify({ current: figures(month, 110), previous: figures(shiftMonth(month, -1), 80) }))
  })
  vi.stubGlobal('fetch', fetchMock)
  const onMonth = vi.fn()
  render(<AdminRecap month={null} onMonth={onMonth} />)
  expect(await screen.findByText('Dives added')).toBeInTheDocument()
  expect(screen.getByText('+30')).toBeInTheDocument()  // 110 clips, 80 the month before
  expect(screen.getByText('First recorded 7 · First perfect 2')).toBeInTheDocument()
  expect(screen.getByText(/1 failed/)).toBeInTheDocument()
  expect(screen.getByLabelText('Active members per week: 1, 3, 2, 0')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Previous month' }))
  expect(onMonth).toHaveBeenCalledWith('2026-10')
  expect(shiftMonth('2026-01', -1)).toBe('2025-12')
})
