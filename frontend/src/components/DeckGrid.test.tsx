import React from 'react'
import { MemoryRouter } from 'react-router-dom'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi, afterEach } from 'vitest'
import DeckGrid, { captureDeckEntryRects, clearDeckEntryRects } from './DeckGrid'
import { startClipDownload } from '../services/clipDownloads'
import { startSessionDownload } from '../services/sessionVideosApi'
import { api } from '../services/api'
import type { Attempt } from '../utils/attemptPresentation'
import type { SharedTrainingSession } from '../services/sessionVideosApi'

vi.mock('../services/api', () => ({ api: { get: vi.fn(), post: vi.fn() } }))
vi.mock('../services/sessionVideosApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/sessionVideosApi')>()),
  startSessionDownload: vi.fn(),
}))
vi.mock('../services/clipDownloads', () => ({
  startClipDownload: vi.fn(),
  clipDownloadUrl: (id: number) => `/downloads/${id}`,
}))

const dive = (id: number, code: string, diverId: number, person: string, day: string, index = 0): Attempt => ({
  id,
  dive_code: code,
  diver_id: diverId,
  person_name: person,
  performance: 'G',
  performance_numeric: 3,
  height: '3m',
  dive_datetime: `${day}T10:0${index}:00`,
  session_id: 1,
  is_lineup: false,
  is_sync: false,
  platform_type: 'springboard',
  position: 'C',
  official_dd: 2.1,
  raw_caption: '',
  video_uuid: `uuid-${id}`,
} as Attempt)

const attempts: Attempt[] = [
  // 25 November: Léa (3 dives), Marc (1 dive)
  dive(1, '103B', 11, 'Léa', '2026-11-25', 0),
  dive(2, '105C', 11, 'Léa', '2026-11-25', 1),
  dive(3, '203C', 11, 'Léa', '2026-11-25', 2),
  dive(4, '103B', 12, 'Marc', '2026-11-25', 0),
  // 24 November: Léa again — decks are per session day, not global
  dive(5, '107C', 11, 'Léa', '2026-11-24', 0),
  dive(6, '5233D', 13, 'Nina', '2026-11-24', 0),
]

const session = (id: number, date: string): SharedTrainingSession => ({
  session_id: id,
  date,
  videos: [],
  video_count: 2,
  total_duration: 3420,
  total_bytes: 0,
  has_more: false,
  can_manage: true,
})

const renderGrid = (props: Partial<Parameters<typeof DeckGrid>[0]> = {}) =>
  render(
    <MemoryRouter>
      <DeckGrid attempts={attempts} onOpen={vi.fn()} {...props} />
    </MemoryRouter>,
  )

afterEach(() => {
  document.body.style.overflow = ''
})

beforeEach(() => {
  // A handoff left over from another test must never drive an entry.
  clearDeckEntryRects()
  vi.clearAllMocks()
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
  })
  vi.mocked(api.post).mockResolvedValue({ data: { path: '/share/session/31#tok' } })
})

/** Fake "previous view" card: connected to the document with a real rect. */
function fakeVisibleCard(id: number, left: number, top: number, width: number, height: number) {
  const el = document.createElement('div')
  el.setAttribute('data-attempt-id', String(id))
  el.getBoundingClientRect = () =>
    ({ left, top, width, height, right: left + width, bottom: top + height, x: left, y: top, toJSON: () => ({}) }) as DOMRect
  el.getClientRects = () => [{ left, top, width, height } as DOMRect] as unknown as DOMRectList
  document.body.appendChild(el)
  return el
}

it('groups dives into one deck per diver under each session date', () => {
  renderGrid()
  // Two date sections, decks carry the diver name and the dive count.
  expect(screen.getByRole('button', { name: "Open Léa's deck — 3 dives" })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: "Open Marc's deck — 1 dive" })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: "Open Nina's deck — 1 dive" })).toBeInTheDocument()
  // Every section keeps its own deck: Léa appears under both dates — the deck
  // caption plus the top card's name overlay, twice per deck.
  expect(screen.getAllByText('Léa').length).toBe(4)
  // The stack shows the top card plus depth cards of real dives (3 visible per deck max).
  expect(document.querySelectorAll('.deck-card').length).toBe(3 + 1 + 1 + 1)
})

it('deck separators carry the date-group quick actions', async () => {
  // One day holds a session bundle (share offered), the other only dives.
  renderGrid({ sessions: [session(31, '2026-11-25')] })
  // Both separators get the download glyph; the clips-only label wins here
  // because the mocked bundle carries no video.
  expect(screen.getAllByRole('button', { name: 'Download the clips' })).toHaveLength(2)
  // The session line additionally offers the share glyph.
  expect(screen.getAllByRole('button', { name: 'Copy the session share link' })).toHaveLength(1)
  // Downloading a session day runs the group's dives through the clip flow.
  await userEvent.click(screen.getAllByRole('button', { name: 'Download the clips' })[0])
  await waitFor(() => expect(startClipDownload).toHaveBeenCalled())
  expect(startSessionDownload).not.toHaveBeenCalled()
  // Sharing copies the absolute session link.
  await userEvent.click(screen.getByRole('button', { name: 'Copy the session share link' }))
  await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith(new URL('/share/session/31#tok', window.location.origin).href))
})

it('same-day dives from separate sessions pile into separate decks', async () => {
  // Two pool sessions sharing one calendar date: the deck is per séance, not
  // per day — the bot's review on the grouping data model.
  const twoSessions: Attempt[] = [
    { ...dive(1, '103B', 11, 'Léa', '2026-11-25', 0), session_id: 101 },
    { ...dive(2, '105C', 11, 'Léa', '2026-11-25', 1), session_id: 101 },
    { ...dive(3, '203C', 11, 'Léa', '2026-11-25', 2), session_id: 202 },
  ]
  renderGrid({ attempts: twoSessions })
  expect(screen.getByRole('button', { name: "Open Léa's deck — 2 dives" })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: "Open Léa's deck — 1 dive" })).toBeInTheDocument()
  // Expanding a deck opens only its own session's dives.
  await userEvent.click(screen.getByRole('button', { name: "Open Léa's deck — 1 dive" }))
  const sheet = screen.getByRole('dialog', { name: "Léa's dives for this session" })
  expect(within(sheet).getAllByText('203C').length).toBeGreaterThan(0)
  expect(within(sheet).queryByText('103B')).not.toBeInTheDocument()
})

it('clicking a deck expands a sheet with only that diver’s dives', async () => {
  renderGrid()
  await userEvent.click(screen.getByRole('button', { name: "Open Léa's deck — 3 dives" }))
  const sheet = screen.getByRole('dialog', { name: "Léa's dives for this session" })
  expect(sheet).toBeInTheDocument()
  // The dive appears as the card caption and the thumbnail's sr-only code.
  expect(within(sheet).getAllByText('103B').length).toBeGreaterThan(0)
  // Other divers' dives stay out of Léa's sheet.
  expect(within(sheet).queryByText('5233D')).not.toBeInTheDocument()
  expect(within(sheet).queryByText('107C')).not.toBeInTheDocument()
  // Body scroll is locked while the sheet is open.
  expect(document.body.style.overflow).toBe('hidden')
})

it('isolates the background while the sheet is open (aria-modal focus isolation)', async () => {
  renderGrid()
  await userEvent.click(screen.getByRole('button', { name: "Open Léa's deck — 3 dives" }))
  const sheet = screen.getByRole('dialog', { name: "Léa's dives for this session" })
  // Everything outside the sheet is inert, so keyboard focus cannot wander
  // into the background while the modal is open.
  const outside = [...document.body.querySelectorAll('button')].filter((b) => !sheet.contains(b))
  expect(outside.length).toBeGreaterThan(0)
  for (const button of outside) expect(button.closest('[inert]')).not.toBeNull()
  expect(sheet.closest('[inert]')).toBeNull()
  // Escape still closes through the shared overlay owner.
  await userEvent.keyboard('{Escape}')
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
})

it('the close button collapses the sheet and unlocks scrolling', async () => {
  renderGrid()
  await userEvent.click(screen.getByRole('button', { name: "Open Marc's deck — 1 dive" }))
  expect(screen.getByRole('dialog')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Close deck' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(document.body.style.overflow).toBe('')
})

it('Escape and a backdrop click both collapse the sheet', async () => {
  renderGrid()
  await userEvent.click(screen.getByRole('button', { name: "Open Marc's deck — 1 dive" }))
  await userEvent.keyboard('{Escape}')
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: "Open Marc's deck — 1 dive" }))
  // The backdrop is the first child of the overlay, behind the panel.
  await userEvent.click(document.querySelector('.deck-sheet-backdrop') as HTMLElement)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('opening a dive from the sheet reports the attempt and collapses the sheet', async () => {
  const onOpen = vi.fn()
  renderGrid({ onOpen })
  await userEvent.click(screen.getByRole('button', { name: "Open Léa's deck — 3 dives" }))
  await userEvent.click(screen.getByRole('button', { name: /Open 105C attempt/ }))
  expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ id: 2 }))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

const mql = (matches: boolean) => ({
  matches,
  addEventListener: vi.fn(),
  removeEventListener: vi.fn(),
  addListener: vi.fn(),
  removeListener: vi.fn(),
})

it('reduced motion renders static decks with no animation phases', () => {
  ;(window as { matchMedia?: unknown }).matchMedia = vi.fn().mockReturnValue(mql(true))
  try {
    renderGrid()
    const root = document.querySelector('.deck-view') as HTMLElement
    expect(root.classList.contains('deck-view-static')).toBe(true)
    expect(root.classList.contains('deck-settled')).toBe(true)
    // Cards are stacked in place from the first paint: no scattered start phase.
    expect(root.querySelector('.deck-card')).not.toBeNull()
  } finally {
    delete (window as { matchMedia?: unknown }).matchMedia
  }
})

it('with motion allowed, decks animate: scattered start then settled stacks', async () => {
  ;(window as { matchMedia?: unknown }).matchMedia = vi.fn().mockReturnValue(mql(false))
  try {
    renderGrid()
    const root = document.querySelector('.deck-view') as HTMLElement
    // The scattered (unsettled) phase mounts first.
    expect(root.classList.contains('deck-settled')).toBe(false)
    await waitFor(() => expect(root.classList.contains('deck-settled')).toBe(true))
    expect(root.classList.contains('deck-view-static')).toBe(false)
    // Per-card stagger delays are set as CSS custom properties.
    const cards = [...root.querySelectorAll<HTMLElement>('.deck-card')]
    expect(cards.some((card) => card.style.getPropertyValue('--d') !== '')).toBe(true)
  } finally {
    delete (window as { matchMedia?: unknown }).matchMedia
  }
})

it('dates with full session recordings keep their Séance link', () => {
  renderGrid({ sessions: [session(7, '2026-11-25')] })
  const link = screen.getByRole('link', { name: 'Training session · 2 videos' })
  expect(link).toHaveAttribute('href', '/sessions/shared/7')
})

it('a captured entry rect FLIPs the matching card on mount; the rest rise coherently', () => {
  // Dive 1 and dive 4 were visible in the previous view (e.g. the grid of
  // "Mes plongeons"); dives 2, 3, 5, 6 had no card on screen.
  fakeVisibleCard(1, 300, 200, 180, 320)
  fakeVisibleCard(4, 520, 200, 180, 320)
  captureDeckEntryRects(document)
  renderGrid()
  const flipped = document.querySelector('.deck-card[data-attempt-id="1"]') as HTMLElement
  // Origin transform targets the captured rect (per-card FLIP vars set).
  expect(flipped.style.getPropertyValue('--ox')).not.toBe('')
  expect(flipped.style.getPropertyValue('--oy')).not.toBe('')
  expect(flipped.style.getPropertyValue('--os')).not.toBe('')
  expect(flipped.style.getPropertyValue('--orot')).toBe('0deg')
  // Origin cards start fully visible — they WERE on screen.
  expect(flipped.style.getPropertyValue('--oo')).toBe('')
  const risen = document.querySelector('.deck-card[data-attempt-id="6"]') as HTMLElement
  // No origin card: coherent rise from below the row, fading in.
  expect(risen.style.getPropertyValue('--oy')).toBe('84px')
  expect(risen.style.getPropertyValue('--oo')).toBe('0')
  expect(risen.style.getPropertyValue('--orot')).toBe('0deg')
  // Flip mode replaces the pile point: no deck-level pile offset was set.
  expect((document.querySelector('[data-deck]') as HTMLElement).style.getPropertyValue('--fly-x')).toBe('')
  // The stagger machinery is unchanged: every card carries its delay.
  const cards = [...document.querySelectorAll<HTMLElement>('.deck-card')]
  expect(cards.every((card) => card.style.getPropertyValue('--d') !== '')).toBe(true)
})

it('toggling scope replays the choreography from the captured rects', () => {
  const selfLike = attempts.filter((dive) => dive.id === 1 || dive.id === 5)
  const view = render(
    <MemoryRouter>
      <DeckGrid attempts={selfLike} onOpen={vi.fn()} />
    </MemoryRouter>,
  )
  // The user toggles to Communauté: rects are captured from the mounted view…
  fakeVisibleCard(1, 240, 260, 112, 200)
  captureDeckEntryRects(document)
  // …and the new content lands.
  view.rerender(
    <MemoryRouter>
      <DeckGrid attempts={attempts} onOpen={vi.fn()} />
    </MemoryRouter>,
  )
  const flipped = document.querySelector('.deck-card[data-attempt-id="1"]') as HTMLElement
  expect(flipped.style.getPropertyValue('--ox')).not.toBe('')
  const risen = document.querySelector('.deck-card[data-attempt-id="2"]') as HTMLElement
  expect(risen.style.getPropertyValue('--oy')).toBe('84px')
  expect(risen.style.getPropertyValue('--oo')).toBe('0')
})

it('content changes without a captured handoff never replay the entry', async () => {
  const selfLike = attempts.filter((dive) => dive.id === 1 || dive.id === 5)
  const view = render(
    <MemoryRouter>
      <DeckGrid attempts={selfLike} onOpen={vi.fn()} />
    </MemoryRouter>,
  )
  // Wait for the mount entry to finish its settled flip.
  const root = document.querySelector('.deck-view') as HTMLElement
  await waitFor(() => expect(root.classList.contains('deck-settled')).toBe(true))
  view.rerender(
    <MemoryRouter>
      <DeckGrid attempts={attempts} onOpen={vi.fn()} />
    </MemoryRouter>,
  )
  // No capture happened: the stacks stay settled (no origin phase restart).
  expect(root.classList.contains('deck-settled')).toBe(true)
})

it('reduced motion drops a pending handoff and renders static decks', () => {
  ;(window as { matchMedia?: unknown }).matchMedia = vi.fn().mockReturnValue(mql(true))
  try {
    fakeVisibleCard(1, 300, 200, 180, 320)
    captureDeckEntryRects(document)
    renderGrid()
    const root = document.querySelector('.deck-view') as HTMLElement
    expect(root.classList.contains('deck-view-static')).toBe(true)
    expect(root.classList.contains('decks-done')).toBe(true)
    // No origin transforms were applied: everything is instant.
    for (const card of document.querySelectorAll<HTMLElement>('.deck-card')) {
      expect(card.style.getPropertyValue('--ox')).toBe('')
      expect(card.style.getPropertyValue('--oo')).toBe('')
    }
  } finally {
    delete (window as { matchMedia?: unknown }).matchMedia
  }
})
