import { act, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../services/api'
import { clearIntentData } from '../services/intentCache'
import { warmNavigationData } from '../services/navigationData'
import Sessions from './Sessions'

vi.mock('../services/api', () => ({ api: { get: vi.fn() } }))
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { divers: [] } }) }))
vi.mock('../components/RecentProgress', () => ({ default: () => null }))
vi.mock('../components/SessionDirectionIndicator', () => ({ default: () => null }))

const page = () => render(<MemoryRouter><Sessions /></MemoryRouter>)
const response = { data: [{ id: 1, date: '2026-03-05', location: 'Pool', total_dives: 3, total_personal_dives: 1 }] }
afterEach(() => { clearIntentData(); vi.resetAllMocks(); vi.useRealTimers() })

it('renders a prefetched session on the first commit and refreshes a return visit without a loader', async () => {
  vi.useFakeTimers()
  vi.mocked(api.get).mockResolvedValueOnce(response).mockImplementation(() => new Promise(() => {}))
  await act(async () => warmNavigationData('/sessions', 'all'))
  const first = page()
  expect(first.container.querySelector('.page-loading')).toBeNull()
  expect(screen.getByText('Pool')).toBeInTheDocument()
  await act(async () => {})
  first.unmount()
  expect(api.get).toHaveBeenCalledTimes(1)
  vi.advanceTimersByTime(16_000)
  const second = page()
  expect(screen.getByText('Pool')).toBeInTheDocument()
  expect(second.container.querySelector('.page-loading')).toBeNull()
  expect(api.get).toHaveBeenCalledTimes(2)
  second.unmount()
  clearIntentData()
  expect(page().container.querySelector('.page-loading')).not.toBeNull()
})

it('keeps self and everyone separate', async () => {
  vi.mocked(api.get).mockResolvedValueOnce(response).mockImplementation(() => new Promise(() => {}))
  await act(async () => warmNavigationData('/sessions', 'self'))
  expect(page().container.querySelector('.page-loading')).not.toBeNull()
  expect(screen.queryByText('Pool')).toBeNull()
})
