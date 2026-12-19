import { act, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import { I18nProvider } from '../../i18n/I18nProvider'
import Leaderboard from './Leaderboard'

it('shows the controls and loading rows while the ranking is in flight, then the ranked list', async () => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementation(() => gate.then(() => ({
    ok: true, status: 200,
    json: async () => ({ period: 'week', start: '', end: '', members: [{ user_id: 1, display_name: 'Maxime', attempts: 2, streak_weeks: 1, codes: 1, delta: 0 }] }),
  }) as Response))
  try {
    render(<I18nProvider><MemoryRouter><Leaderboard excluded={new Set()} me={1} /></MemoryRouter></I18nProvider>)
    // While the board is in flight: the final controls are already in place
    // and skeleton rows stand in.
    expect(screen.getByRole('group', { name: 'Ranking category' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Ranking period' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Loading…')
    // The board lands (one ranked member → compact): the header row is
    // unchanged — only the skeleton gives way to the real entry.
    release()
    await screen.findByRole('list', { name: 'Most active' })
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  } finally { fetcher.mockRestore() }
})

it('replaces a stalled ranking with retry and recovers without leaving the page', async () => {
  vi.useFakeTimers()
  const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementation((_url, options) => new Promise((_resolve, reject) => {
    options?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
  }))
  try {
    render(<MemoryRouter><Leaderboard excluded={new Set()} me={1} /></MemoryRouter>)
    expect(screen.getByRole('status')).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(12_000) })
    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    fetcher.mockResolvedValue({ ok:true, status:200, json:async () => ({ period:'week', start:'', end:'', members:[{ user_id:1, display_name:'Maxime', attempts:2, streak_weeks:1, codes:1, delta:0 }] }) } as Response)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name:'Retry' })) })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Maxime/ })).toHaveTextContent('2 dives')
  } finally { fetcher.mockRestore(); vi.useRealTimers() }
})
