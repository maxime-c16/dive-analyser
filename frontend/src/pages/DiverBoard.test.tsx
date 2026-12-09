import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import DiverBoard from './DiverBoard'
import * as api from '../services/clipTriageApi'

vi.mock('react-i18next', () => {
  // Stable identity, like the real hook: effects depend on `t`.
  const t = (key: string, options?: Record<string, unknown>) => (options ? `${key}:${JSON.stringify(options)}` : key)
  return { useTranslation: () => ({ t }) }
})

vi.mock('../services/clipTriageApi', async () => {
  const actual = await vi.importActual<typeof import('../services/clipTriageApi')>('../services/clipTriageApi')
  return {
    ...actual,
    listDiverBoardSessions: vi.fn(),
    getDiverBoard: vi.fn(),
    applyDiverBoard: vi.fn(),
    listClipTriageDivers: vi.fn(),
    getClipTriageCandidate: vi.fn(),
  }
})

const item = (id: number, divers: number[] = [], hint: number | null = null): api.DiverBoardItem => ({
  id, session_video_id: 1, start_s: id * 60, end_s: id * 60 + 6, t: id * 60,
  kind: 'diver', card_url: `/card/${id}`, diver_ids: divers, skipped: false, synchro: false, hint_diver_id: hint,
})

// Clip 1 is already Léa's; clips 2, 3 (looks like Léa) and 4 wait for a name.
const board = (): api.DiverBoard => ({
  session_id: 5, unnamed: 3, total: 4, cards_ready: 4, complete: true, divers: [{ id: 9, display_name: 'Léa' }],
  items: [item(1, [9]), item(2), item(3, [], 9), item(4)],
})

const open = (path = '/triage/board?session=5') =>
  render(<MemoryRouter initialEntries={[path]}><DiverBoard /></MemoryRouter>)
const picture = () => document.querySelector('.diver-board-stage img')?.getAttribute('src')
const name = (who: string) => screen.getByRole('button', { name: new RegExp(`${who}$`) })

describe('DiverBoard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.listDiverBoardSessions).mockResolvedValue([
      { session_id: 5, date: '2026-12-01', title: null, pending: 3, skipped: 0 },
    ])
    vi.mocked(api.listClipTriageDivers).mockResolvedValue({
      items: [
        { id: 9, display_name: 'Léa', is_own: true, has_account: true, suggested: true },
        { id: 4, display_name: 'Tom', is_own: true, has_account: false, suggested: false },
      ],
      total: 2, has_more: false, next_offset: null,
    })
    vi.mocked(api.getDiverBoard).mockResolvedValue(board())
    vi.mocked(api.applyDiverBoard).mockResolvedValue({ done: [], failed: 0 })
  })

  it('shows one unnamed picture at a time and names it with one tap', async () => {
    open('/triage/board')
    await screen.findByRole('button', { name: /Tom$/ })
    expect(api.getDiverBoard).toHaveBeenCalledWith(5, expect.anything())
    expect(picture()).toBe('/card/2') // the named clip 1 is not in the way
    expect(screen.getByText('clipTriage.boardLeft:{"count":3}')).toBeInTheDocument()

    fireEvent.click(name('Tom'))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([2], 'assign', 4, {})
    expect(picture()).toBe('/card/3')
    expect(screen.getByText('clipTriage.boardLeft:{"count":2}')).toBeInTheDocument()
    // A look-alike is marked on its button, never chosen for the reviewer.
    expect(name('Léa')).toHaveAttribute('data-likely')
    expect(name('Léa')).toHaveAttribute('aria-pressed', 'false')
    expect(api.applyDiverBoard).toHaveBeenCalledTimes(1)
  })

  it('goes back to fix a name, sets a clip aside in writing, rejects, and offers the set-aside clips again', async () => {
    open()
    fireEvent.click(await screen.findByRole('button', { name: /Tom$/ }))
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardPrev' }))
    expect(picture()).toBe('/card/2')
    expect(name('Tom')).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(name('Léa'))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([2], 'assign', 9, {})

    // "Ignorer" is saved like in the classic queue: the clip leaves the pile but stays counted.
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardPass' }))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([3], 'skip', undefined, {})
    expect(picture()).toBe('/card/4')
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardReject' }))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([4], 'reject', undefined, {})

    expect(screen.getByText('clipTriage.boardDone')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardReview:{"count":1}' }))
    expect(picture()).toBe('/card/3')
    expect(screen.getByText('clipTriage.boardLeft:{"count":1}')).toBeInTheDocument()
  })

  it('names a synchro pair or several separate dives in one clip', async () => {
    open()
    fireEvent.click(await screen.findByRole('button', { name: /boardSeveral/ }))
    fireEvent.click(name('Léa'))
    expect(api.applyDiverBoard).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'clipTriage.boardSynchro' })).toBeDisabled()
    fireEvent.click(name('Tom'))
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardSynchro' }))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([2], 'assign', 9, { sync_partner_id: 4 })

    expect(picture()).toBe('/card/3')
    fireEvent.click(screen.getByRole('button', { name: /boardSeveral/ }))
    fireEvent.click(name('Tom'))
    fireEvent.click(name('Léa'))
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardSeparate' }))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([3], 'assign', 4, { additional_diver_ids: [9] })
  })

  it('puts the card back when the name was not saved, and plays a wide view at once', async () => {
    vi.mocked(api.applyDiverBoard).mockResolvedValue({ done: [], failed: 1 })
    vi.mocked(api.getDiverBoard).mockResolvedValue({ ...board(), items: [item(2), { ...item(3), kind: 'wide' as const }] })
    vi.mocked(api.getClipTriageCandidate).mockResolvedValue({
      preview_url: '/preview/3', preview_start_s: 0, video_play_url: '/play', start_s: 1, end_s: 7,
    } as api.ClipCandidate)
    open()
    fireEvent.click(await screen.findByRole('button', { name: /Tom$/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('boardFailed')
    expect(screen.getByText('clipTriage.boardLeft:{"count":2}')).toBeInTheDocument()
    await waitFor(() => expect(document.querySelector('.diver-board-stage video')?.getAttribute('src')).toBe('/preview/3'))
    expect(api.getClipTriageCandidate).toHaveBeenCalledWith(3)
  })
})
