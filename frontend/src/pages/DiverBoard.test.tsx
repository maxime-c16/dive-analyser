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

const item = (id: number, hint: number | null = null): api.DiverBoardItem => ({
  id, session_video_id: 1, start_s: id * 60, end_s: id * 60 + 6, t: id * 60,
  kind: 'diver', card_url: `/api/v1/clip-triage/candidates/${id}/card?w=1`, hint_diver_id: hint,
})

function board(ids: number[], hints: Record<number, number> = {}): api.DiverBoard {
  return {
    session_id: 5, scope: 'pending', counts: { pending: ids.length, skipped: 3 }, total: ids.length,
    cards_ready: ids.length, hint_divers: Object.keys(hints).length ? [{ id: 9, display_name: 'Léa' }] : [],
    items: ids.map((id) => item(id, hints[id] ?? null)),
  }
}

function open(path = '/triage/board') {
  return render(<MemoryRouter initialEntries={[path]}><DiverBoard /></MemoryRouter>)
}

describe('DiverBoard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.listDiverBoardSessions).mockResolvedValue([
      { session_id: 5, date: '2026-12-01', title: null, pending: 4, skipped: 3 },
    ])
    vi.mocked(api.listClipTriageDivers).mockResolvedValue({
      items: [
        { id: 9, display_name: 'Léa', is_own: true, has_account: true, suggested: true },
        { id: 4, display_name: 'Tom', is_own: true, has_account: false, suggested: false },
      ],
      total: 2, has_more: false, next_offset: null,
    })
    vi.mocked(api.getDiverBoard).mockResolvedValue(board([1, 2, 3, 4], { 3: 9 }))
  })

  it('opens the newest session and names several cards in one action, then undoes it', async () => {
    vi.mocked(api.applyDiverBoard).mockResolvedValue({ done: [1, 3], failed: 0 })
    open()
    const first = await screen.findByRole('button', { name: 'clipTriage.boardCard:{"n":1}' })
    expect(api.getDiverBoard).toHaveBeenCalledWith(5, 'pending')

    fireEvent.click(first)
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardCard:{"n":3}' }))
    // No diver chosen yet: nothing can be named by accident.
    expect(screen.getByRole('button', { name: /boardPickDiver/ })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: /Tom/ }))
    vi.mocked(api.getDiverBoard).mockResolvedValue(board([2, 4]))
    fireEvent.click(screen.getByRole('button', { name: /boardAssign.*Tom.*2/ }))
    await waitFor(() => expect(api.applyDiverBoard).toHaveBeenCalledWith([1, 3], 'assign', 4))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'clipTriage.boardCard:{"n":3}' })).toBeNull())

    vi.mocked(api.applyDiverBoard).mockResolvedValue({ done: [1, 3], failed: 0 })
    fireEvent.click(screen.getByRole('button', { name: /clipTriage.undo/ }))
    await waitFor(() => expect(api.applyDiverBoard).toHaveBeenLastCalledWith([1, 3], 'reset', undefined))
  })

  it('selects a range, proposes agreed look-alikes and sets clips aside', async () => {
    vi.mocked(api.applyDiverBoard).mockResolvedValue({ done: [1, 2, 3], failed: 1 })
    open('/triage/board?session=5')
    fireEvent.click(await screen.findByRole('button', { name: 'clipTriage.boardCard:{"n":1}' }))
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardCard:{"n":4}' }), { shiftKey: true })
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardSkip' }))
    await waitFor(() => expect(api.applyDiverBoard).toHaveBeenCalledWith([1, 2, 3, 4], 'skip', undefined))
    expect(await screen.findByRole('alert')).toHaveTextContent('boardFailed')

    // The hint is only a pre-selection: the reviewer still confirms it.
    fireEvent.click(screen.getByRole('button', { name: /Léa/ }))
    fireEvent.click(screen.getByRole('button', { name: /boardProposed/ }))
    expect(screen.getByRole('button', { name: 'clipTriage.boardCard:{"n":3}' })).toHaveAttribute('aria-pressed', 'true')
    expect(api.applyDiverBoard).toHaveBeenCalledTimes(1)
  })

  it('shows set-aside clips and puts them back', async () => {
    vi.mocked(api.applyDiverBoard).mockResolvedValue({ done: [2], failed: 0 })
    open('/triage/board?session=5&scope=skipped')
    fireEvent.click(await screen.findByRole('button', { name: 'clipTriage.boardCard:{"n":2}' }))
    expect(api.getDiverBoard).toHaveBeenCalledWith(5, 'skipped')
    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardRestore' }))
    await waitFor(() => expect(api.applyDiverBoard).toHaveBeenCalledWith([2], 'reset', undefined))
  })
})
