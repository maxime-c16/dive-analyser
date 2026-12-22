import React from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import Claim from './Claim'
import { peekClaim, redeemClaim } from '../services/depositsApi'

const refresh = vi.fn().mockResolvedValue(undefined)
const session = vi.hoisted(() => ({ user: null as { user_id: number } | null }))
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: session.user, refresh }) }))
vi.mock('../services/depositsApi', async original => ({
  ...await original<typeof import('../services/depositsApi')>(),
  peekClaim: vi.fn(), redeemClaim: vi.fn(),
}))
vi.mock('../components/BatchDownload', () => ({
  default: ({ diverId, claimedAt }: { diverId: number; claimedAt: string }) => <p>Downloading {diverId} {claimedAt}</p>,
}))
beforeEach(() => {
  vi.clearAllMocks()
  session.user = null
  vi.mocked(peekClaim).mockResolvedValue({ valid: true, batch_id: '*', diver_id: 7, diver_name: 'Alice', pending: 2 })
  vi.mocked(redeemClaim).mockResolvedValue({ batch_id: '*', diver_id: 7, accepted: 2, claimed_at: '2026-12-11T20:00:00.123456' })
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
})
function renderClaim(download = false) {
  render(<React.StrictMode><MemoryRouter initialEntries={[`/claim#t=token${download ? '&action=download' : ''}`]}><Routes>
    <Route path="/claim" element={<Claim />} />
  </Routes></MemoryRouter></React.StrictMode>)
}
it('claims the dives as soon as the link is opened, once even in StrictMode', async () => {
  renderClaim()
  expect(await screen.findByText('2 dives added to your library.')).toBeInTheDocument()
  expect(redeemClaim).toHaveBeenCalledTimes(1)
  expect(refresh).toHaveBeenCalledTimes(1)
  expect(screen.getByRole('link', { name: 'Open my library' })).toHaveAttribute('href', '/dives')
})
it('downloads exactly the claimed clips from the download link', async () => {
  renderClaim(true)
  expect(await screen.findByText('Downloading 7 2026-12-11T20:00:00.123456')).toBeInTheDocument()
  expect(redeemClaim).toHaveBeenCalledTimes(1)
})
it('waits for visibility before consuming the link', async () => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
  renderClaim()
  await screen.findByRole('button', { name: 'Claim my dives' })
  expect(redeemClaim).not.toHaveBeenCalled()
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
  document.dispatchEvent(new Event('visibilitychange'))
  await waitFor(() => expect(redeemClaim).toHaveBeenCalledTimes(1))
})
it('claims a second link opened in the same tab instead of showing the first result', async () => {
  let navigate: ReturnType<typeof useNavigate> | undefined
  function Navigator() {
    navigate = useNavigate()
    return null
  }
  vi.mocked(peekClaim).mockImplementation(async token => (
    token === 'first'
      ? { valid: true, batch_id: '*', diver_id: 7, diver_name: 'Alice', pending: 2 }
      : { valid: true, batch_id: '*', diver_id: 8, diver_name: 'Bruno', pending: 1 }
  ))
  vi.mocked(redeemClaim).mockImplementation(async token => (
    token === 'first'
      ? { batch_id: '*', diver_id: 7, accepted: 2, claimed_at: '2026-12-11T20:00:00' }
      : { batch_id: '*', diver_id: 8, accepted: 1, claimed_at: '2026-12-11T21:00:00' }
  ))
  render(<React.StrictMode><MemoryRouter initialEntries={['/claim#t=first']}><Navigator /><Routes>
    <Route path="/claim" element={<Claim />} />
  </Routes></MemoryRouter></React.StrictMode>)
  expect(await screen.findByText('2 dives added to your library.')).toBeInTheDocument()
  expect(screen.getByText('Alice')).toBeInTheDocument()

  act(() => navigate?.('/claim#t=second'))

  expect(await screen.findByText('1 dive added to your library.')).toBeInTheDocument()
  expect(screen.getByText('Bruno')).toBeInTheDocument()
  expect(screen.queryByText('Alice')).not.toBeInTheDocument()
  expect(vi.mocked(redeemClaim).mock.calls.map(([token]) => token)).toEqual(['first', 'second'])
  expect(refresh).toHaveBeenCalledTimes(2)
})
it('keeps the button to retry when the claim fails', async () => {
  vi.mocked(redeemClaim).mockRejectedValueOnce(new Error('offline'))
  renderClaim()
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  expect(refresh).not.toHaveBeenCalled()
  act(() => screen.getByRole('button', { name: 'Claim my dives' }).click())
  expect(await screen.findByText('2 dives added to your library.')).toBeInTheDocument()
  expect(redeemClaim).toHaveBeenCalledTimes(2)
})
it('opens again from another link of the same email', async () => {
  vi.mocked(redeemClaim).mockResolvedValue({ batch_id: '*', diver_id: 7, accepted: 2, claimed_at: '2026-12-11T20:00:00.123456', reopened: true })
  renderClaim()
  expect(await screen.findByText('The 2 dives from this email are in your library.')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Open my library' })).toHaveAttribute('href', '/dives')
})
it('sends a used link through sign-in and back, without the token in the address', async () => {
  vi.mocked(peekClaim).mockRejectedValue(new Error('404'))
  function SignIn() {
    const location = useLocation()
    return <p>from {(location.state as { from: string }).from} at {location.pathname + location.search}</p>
  }
  render(<MemoryRouter initialEntries={['/claim#t=token&action=download']}><Routes>
    <Route path="/claim" element={<Claim />} />
    <Route path="/login" element={<SignIn />} />
  </Routes></MemoryRouter>)
  fireEvent.click(await screen.findByRole('link', { name: 'Sign in' }))
  expect(screen.getByText('from /claim#t=token&action=download at /login')).toBeInTheDocument()
})
it('points a signed-in member at their library when the link is over', async () => {
  session.user = { user_id: 7 }
  vi.mocked(peekClaim).mockRejectedValue(new Error('404'))
  renderClaim()
  expect(await screen.findByRole('link', { name: 'Open my library' })).toHaveAttribute('href', '/dives')
  expect(screen.queryByRole('link', { name: 'Sign in' })).toBeNull()
})
