import { clearRouteReads } from '../services/routeRead'
/** Calendar past view (profil 11 C5): the "next three months" empty notice
 * never renders under past sessions the screen actually shows. */
import React from 'react'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import Calendar from './Calendar'

vi.mock('../calendar/api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../calendar/api')>(),
  calendarApi: {
    media: vi.fn(), me: vi.fn(), calendars: vi.fn(), occurrences: vi.fn(), setAbsence: vi.fn(),
  },
}))
vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { user_id: 1, display_name: 'Me', is_admin: false, email: 'x@x.x' } }),
}))
vi.mock('../navigation/mobileShellActions', () => ({ MobileShellActions: () => null }))

import { calendarApi } from '../calendar/api'

const event = { id: 2, title: 'Plongeon Champigny', status: 'published', event_type: 'training',
  audience: 'group', timezone: 'Europe/Paris', calendar_kind: 'group', resources: [], occurrences: [],
  description: '', can_edit: false, changes: [] }

const monthString = (offsetDays: number) => {
  const day = new Date(Date.now() + offsetDays * 86_400_000)
  return new Intl.DateTimeFormat('sv', { timeZone: 'Europe/Paris' }).format(day)
}

const occurrence = (localDate: string) => ({ id: 7, event, local_date: localDate,
  local_end_date: localDate, local_start: '12:00', local_end: '13:30', status: 'scheduled',
  can_report_absence: false, my_absence_reported: false, my_interest: null,
  changes: [], going: { interested: 0, maybe: 0, people: [] } } as never)

beforeEach(() => {
  clearRouteReads()
  vi.clearAllMocks()
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [] })
  vi.mocked(calendarApi.me).mockResolvedValue({ clubs: [] } as never)
  vi.mocked(calendarApi.calendars).mockResolvedValue({ items: [] } as never)
  vi.mocked(calendarApi.occurrences).mockImplementation(async (from: string, _to: string) => {
    const past = new Date(from).getTime() < Date.now() - 86_400_000
    return past ? [occurrence(monthString(-5))] : []
  })
})

function renderView(search: string) {
  return render(<MemoryRouter initialEntries={[`/calendar${search}`]}><Calendar /></MemoryRouter>)
}

it('never shows the next-three-months notice under visible past sessions', async () => {
  renderView('?past=1')
  expect(await screen.findByText('Plongeon Champigny')).toBeInTheDocument()
  expect(screen.queryByText('Nothing scheduled in the next three months.')).not.toBeInTheDocument()
  expect(screen.queryByText('Nothing recorded in the past three months.')).not.toBeInTheDocument()
})

it('names the past window honestly when it is empty too', async () => {
  vi.mocked(calendarApi.occurrences).mockResolvedValue([])
  renderView('?past=1')
  expect(await screen.findByText('Nothing recorded in the past three months.')).toBeInTheDocument()
})

it('names the empty past window even when upcoming sessions are non-empty', async () => {
  // The past claim is about the PAST window alone: a scheduled future
  // session never erases the honest "nothing recorded" notice (the old
  // cross-condition on !upcoming.length suppressed it).
  vi.mocked(calendarApi.occurrences).mockImplementation(async (from: string) => {
    // The upcoming window opens on (today - 1) so a naive "before today"
    // classification can swallow it at test-time hours: the PAST window
    // (from 92 days back) is what stays "past" here.
    const past = new Date(from).getTime() < Date.now() - 2 * 86_400_000
    return past ? [] : [occurrence(monthString(40))]
  })
  renderView('?past=1')
  // The future dive is visible (next-card holds one, agenda the other)…
  expect((await screen.findAllByText('Plongeon Champigny')).length).toBeGreaterThan(0)
  // …and the past emptiness stays stated beside it.
  expect(screen.getByText('Nothing recorded in the past three months.')).toBeInTheDocument()
})

it('handles a failed past window: retries and no empty claim until real data', async () => {
  const user = userEvent.setup()
  // Only the 92-day past window fails on its first call; the retried call
  // answers with a real (empty) array.
  let pastFails = true
  vi.mocked(calendarApi.occurrences).mockImplementation(async (from: string, to: string) => {
    if (Date.parse(to) - Date.parse(from) === 92 * 86_400_000) {
      if (pastFails) { pastFails = false; throw new Error('down') }
      return []
    }
    return []
  })
  renderView('?past=1')
  // The failing past request surfaces its own retryable error state (the
  // past-view banner carries a Retry of its own).
  expect(await screen.findByText('The calendar could not be loaded.')).toBeInTheDocument()
  expect(screen.queryByText('Nothing recorded in the past three months.')).not.toBeInTheDocument()
  // Retry: the next past call answers honestly with an empty array and the
  // claim is then truthful.
  await user.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(screen.getByText('Nothing recorded in the past three months.')).toBeInTheDocument())
  expect(screen.queryByText('The calendar could not be loaded.')).not.toBeInTheDocument()
})


it('keeps the upcoming notice for the default upcoming view', async () => {
  renderView('')
  expect(await screen.findByText('Nothing scheduled in the next three months.')).toBeInTheDocument()
})

it('restores a calendar window immediately on a return visit', async () => {
  const first = renderView('?past=1')
  await screen.findByText('Plongeon Champigny')
  first.unmount()
  vi.mocked(calendarApi.occurrences).mockClear()
  const second = renderView('?past=1')
  expect(screen.getByText('Plongeon Champigny')).toBeInTheDocument()
  expect(second.container.querySelector('.page-loading')).toBeNull()
  expect(calendarApi.occurrences).not.toHaveBeenCalled()
  second.unmount()
})

it('separates other media on the same day and keeps media-only dates reachable', async () => {
  const date = monthString(0)
  vi.mocked(calendarApi.occurrences).mockResolvedValue([{ ...(occurrence(date) as object), shared_session_id: 8 } as never])
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [
    { date, session_id: 8, recordings: 2, clips: 4 },
    { date, session_id: 9, standalone: true, recordings: 0, clips: 17 },
  ] })
  renderView('?view=month&media=1')
  expect(await screen.findByText('4 clips')).toHaveAttribute('href', `/dives?scope=all&session=8&day=${date}`)
  expect(screen.getByText('2 recordings')).toHaveAttribute('href', '/sessions/shared/8')
  expect(screen.getByRole('heading', { name: 'Outside sessions' })).toBeInTheDocument()
  expect(screen.getByText('17 clips')).toHaveAttribute('href', `/dives?scope=all&session=9&day=${date}&dayOnly=1`)
})

it('opens media from a day without scheduled events', async () => {
  vi.mocked(calendarApi.occurrences).mockResolvedValue([])
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [
    { date: monthString(0), session_id: 32, standalone: true, recordings: 0, clips: 11 },
  ] })
  renderView('?view=month')
  expect(await screen.findByText('11 clips')).toHaveAttribute('href', `/dives?scope=all&session=32&day=${monthString(0)}&dayOnly=1`)
  expect(screen.queryByText('Other media this day')).not.toBeInTheDocument()
})

it('isolates standalone clips even when the training has only a recording', async () => {
  const date = monthString(0)
  vi.mocked(calendarApi.occurrences).mockResolvedValue([{ ...(occurrence(date) as object), shared_session_id: 8 } as never])
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [
    { date, session_id: 8, standalone: false, recordings: 1, clips: 0 },
    { date, session_id: 9, standalone: true, recordings: 0, clips: 16 },
  ] })
  renderView('?view=month&media=1')
  expect(await screen.findByText('1 recording')).toHaveAttribute('href', '/sessions/shared/8')
  await userEvent.click(screen.getByRole('button', { name: 'Outside sessions' }))
  expect(screen.queryByText('1 recording')).toBeNull()
  expect(screen.queryByText('Plongeon Champigny')).toBeNull()
  expect(screen.getByText('16 clips')).toHaveAttribute('href', `/dives?scope=all&session=9&day=${date}&dayOnly=1`)
  expect(screen.getByRole('button', { name: /16 clips/ })).toHaveAttribute('aria-pressed', 'true')
})

it('includes days without an event in past history, without claiming that history is empty', async () => {
  const date = monthString(-3)
  vi.mocked(calendarApi.occurrences).mockResolvedValue([])
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [
    { date, session_id: 32, standalone: true, recordings: 0, clips: 11 },
  ] })
  const { container } = renderView('?past=1')
  await waitFor(() => expect(container.querySelector('.cal-agenda.is-past')).toHaveTextContent('11 clips'))
  expect(screen.queryByText('Nothing recorded in the past three months.')).toBeNull()
})

it('keeps sessions distinct and does not invent an event for media from another calendar', async () => {
  const date = monthString(0)
  vi.mocked(calendarApi.occurrences).mockResolvedValue([8, 9].map(id =>
    ({ ...(occurrence(date) as object), id, shared_session_id: id } as never)))
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [
    { date, session_id: 8, standalone: false, recordings: 1, clips: 3 },
    { date, session_id: 9, standalone: false, recordings: 2, clips: 5 },
    { date, session_id: 10, standalone: false, recordings: 0, clips: 7 },
  ] })
  renderView('?view=month&media=1')
  expect(await screen.findByText('3 clips')).toHaveAttribute('href', `/dives?scope=all&session=8&day=${date}`)
  expect(screen.getByText('7 clips')).toHaveAttribute('href', `/dives?scope=all&session=10&day=${date}`)
  expect(screen.getByText('5 clips')).toHaveAttribute('href', `/dives?scope=all&session=9&day=${date}`)
  expect(screen.getByText('Other media this day')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Outside sessions' }))
  expect(screen.queryByText('7 clips')).toBeNull()
})

it('marks only the recording day when an event moves', async () => {
  vi.mocked(calendarApi.occurrences).mockResolvedValue([{ ...(occurrence('2026-11-18') as object), shared_session_id: 8 } as never])
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [
    { date: '2026-11-17', session_id: 8, standalone: false, recordings: 1, clips: 2 },
  ] })
  renderView('?view=month&date=2026-11-17')
  expect(await screen.findByText('2 clips')).toBeInTheDocument()
  expect(screen.getAllByRole('button', { name: /2 clips/ })).toHaveLength(1)
  expect(screen.getByRole('button', { name: /2 clips/ })).toHaveAttribute('data-cal-day', '2026-11-17')
})

it('shows a moved event’s clips only on the recording day in the agenda', async () => {
  const date = monthString(-3)
  vi.mocked(calendarApi.occurrences).mockImplementation(async from => from < monthString(0)
    ? [{ ...(occurrence(monthString(-5)) as object), shared_session_id: 8 } as never] : [])
  vi.mocked(calendarApi.media).mockResolvedValue({ items: [
    { date, session_id: 8, standalone: false, recordings: 0, clips: 2 },
  ] })
  renderView('?past=1')
  await screen.findByText('Plongeon Champigny')
  const link = await screen.findByText('2 clips')
  expect(link.closest('.cal-day')?.querySelector('time')).toHaveAttribute('datetime', date)
  expect(screen.getAllByText('2 clips')).toHaveLength(1)
})

it('keeps the first session visible on return to a tall mobile day', async () => {
  vi.stubGlobal('innerWidth', 390)
  vi.stubGlobal('innerHeight', 700)
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  const scroll = vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
  const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    return this.matches('.cal-sheet') ? new DOMRect(0, 400, 390, 950) : new DOMRect()
  })
  try {
    render(<MemoryRouter initialEntries={[{ pathname: '/calendar', search: '?view=month', state: { revealDay: true } }]}><Calendar /></MemoryRouter>)
    await waitFor(() => expect(scroll).toHaveBeenCalledWith(expect.objectContaining({ top: 384 })))
    scroll.mockClear()
    await userEvent.click(document.querySelector('[data-cal-day][aria-pressed="true"]')!)
    expect(scroll).toHaveBeenCalledWith(expect.objectContaining({ top: 384 }))
  } finally {
    rect.mockRestore()
    scroll.mockRestore()
    vi.unstubAllGlobals()
  }
})
