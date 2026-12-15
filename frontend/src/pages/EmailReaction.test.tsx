import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import EmailReaction from './EmailReaction'
import { answerFromEmail, reactFromEmail } from '../services/depositsApi'

vi.mock('../services/depositsApi', async original => ({
  ...await original<typeof import('../services/depositsApi')>(),
  reactFromEmail: vi.fn(),
  answerFromEmail: vi.fn(),
}))
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(reactFromEmail).mockResolvedValue({ kind: 'trou', label: '🕳️ Un trou', dive_code: '5134D', diver_name: 'Léa' })
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
})
function open(hash: string) {
  render(<MemoryRouter initialEntries={[`/react${hash}`]}><Routes><Route path="/react" element={<EmailReaction />} /></Routes></MemoryRouter>)
}
it('sends the reaction of the link once and says who received it', async () => {
  open('#t=tok&d=42&k=trou')
  expect(await screen.findByRole('heading', { name: '🕳️ Un trou' })).toBeInTheDocument()
  expect(screen.getByText('Sent to Léa for the 5134D.')).toBeInTheDocument()
  expect(reactFromEmail).toHaveBeenCalledTimes(1)
  expect(reactFromEmail).toHaveBeenCalledWith({ token: 'tok', diveId: 42, kind: 'trou' })
  expect(screen.getByRole('link', { name: 'Open the app' })).toHaveAttribute('href', '/dives')
})
it('does nothing for a hidden tab or a broken link', async () => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
  open('#t=tok&d=42&k=trou')
  expect(reactFromEmail).not.toHaveBeenCalled()
})
it('explains a link that no longer works', async () => {
  vi.mocked(reactFromEmail).mockRejectedValue(new Error('404'))
  open('#t=tok&d=42&k=trou')
  expect(await screen.findByText('This link no longer works. Open the app to react there.')).toBeInTheDocument()
})
it('records an answer for the next session', async () => {
  vi.mocked(answerFromEmail).mockResolvedValue({ state: 'interested', title: 'Entraînement', starts_at: null })
  open('#t=tok&o=12&k=interested')
  expect(await screen.findByRole('heading', { name: 'Noted: you are coming' })).toBeInTheDocument()
  expect(answerFromEmail).toHaveBeenCalledWith({ token: 'tok', occurrenceId: 12, state: 'interested' })
  expect(reactFromEmail).not.toHaveBeenCalled()
  expect(screen.getByRole('link', { name: 'Open the app' })).toHaveAttribute('href', '/calendar')
})
