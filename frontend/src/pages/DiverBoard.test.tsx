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
  kind: 'diver', card_url: `/api/v1/clip-triage/candidates/${id}/card?w=1`, diver_ids: divers, hint_diver_id: hint,
})

// Clip 1 is already Léa's, clip 3 looks like her, clips 2 and 4 are open.
function board(): api.DiverBoard {
  return {
    session_id: 5, unnamed: 3, total: 4, cards_ready: 4, divers: [{ id: 9, display_name: 'Léa' }],
    items: [item(1, [9]), item(2), item(3, [], 9), item(4)],
  }
}

function open(path = '/triage/board') {
  return render(<MemoryRouter initialEntries={[path]}><DiverBoard /></MemoryRouter>)
}

const card = (n: number) => screen.getByRole('button', { name: new RegExp(`^clipTriage.boardCard:\\{"n":${n}\\}`) })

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

  it('shows every clip with its name and saves nothing until a diver is in hand', async () => {
    open()
    await screen.findByRole('button', { name: /boardCard:\{"n":4\}/ })
    expect(api.getDiverBoard).toHaveBeenCalledWith(5)
    expect(card(1)).toHaveTextContent('Léa')
    expect(card(3)).not.toHaveTextContent('Léa') // a look-alike is not a name
    expect(screen.getByText('clipTriage.boardPickDiver')).toBeInTheDocument()

    fireEvent.click(card(2))
    expect(api.applyDiverBoard).not.toHaveBeenCalled()
  })

  it('names each tapped clip at once, shows it on the card and takes it back on a second tap', async () => {
    open('/triage/board?session=5')
    await screen.findByRole('button', { name: /boardCard:\{"n":4\}/ })
    fireEvent.click(await screen.findByRole('button', { name: /Tom/ }))
    expect(screen.getByText('clipTriage.boardTap:{"name":"Tom"}')).toBeInTheDocument()

    fireEvent.click(card(2))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([2], 'assign', 4)
    expect(card(2)).toHaveTextContent('Tom')
    expect(card(2)).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /^\d* ?Tom/ })).toHaveTextContent('1')

    // Someone else's clip is renamed by the same tap; a second tap takes the name off.
    fireEvent.click(card(1))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([1], 'assign', 4)
    fireEvent.click(card(1))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([1], 'reset', undefined)
    expect(card(1)).not.toHaveTextContent('Tom')

    // The look-alike mark only shows for the diver in hand.
    fireEvent.click(screen.getByRole('button', { name: /^\d* ?Léa/ }))
    expect(card(3)).toHaveTextContent('clipTriage.boardMaybe:{"name":"Léa"}')
    expect(api.applyDiverBoard).toHaveBeenCalledTimes(3)
  })

  it('names a range, marks false detections and reports refused clips', async () => {
    vi.mocked(api.applyDiverBoard).mockResolvedValue({ done: [2, 3], failed: 1 })
    open('/triage/board?session=5')
    await screen.findByRole('button', { name: /boardCard:\{"n":4\}/ })
    fireEvent.click(await screen.findByRole('button', { name: /Tom/ }))
    fireEvent.click(card(2))
    fireEvent.click(card(4), { shiftKey: true })
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([2, 3, 4], 'assign', 4)
    expect(await screen.findByRole('alert')).toHaveTextContent('boardFailed')

    fireEvent.click(screen.getByRole('button', { name: 'clipTriage.boardReject' }))
    fireEvent.click(card(1))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([1], 'reject', undefined)
    expect(card(1)).toHaveTextContent('clipTriage.boardReject')
    fireEvent.click(card(1))
    expect(api.applyDiverBoard).toHaveBeenLastCalledWith([1], 'reset', undefined)

    // "To name" hides clips that already carry a name.
    await waitFor(() => expect(card(1)).toHaveTextContent('Léa'), { timeout: 3000 })
    fireEvent.click(screen.getByRole('button', { name: /boardPending/ }))
    expect(screen.getAllByRole('button', { name: /^clipTriage.boardCard/ })).toHaveLength(3)
  })
})
