import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../services/api'
import { clearIntentData } from '../services/intentCache'
import Journey from './Journey'

vi.mock('../services/api', () => ({ api: { get: vi.fn() } }))
vi.mock('../components/JourneyTimeline', () => ({ default: () => <div>Timeline ready</div> }))
vi.mock('../navigation/mobileShellActions', () => ({ MobileShellActions: () => null }))
afterEach(() => { clearIntentData(); vi.resetAllMocks() })

it('loads only visible Journey data, reuses it on return, and isolates filter changes', async () => {
  vi.mocked(api.get).mockResolvedValue({ data: {
    overview: { total_dives: 120, unique_dive_combinations: 30, days_of_training: 42 },
    growth: { improvement: 1, trajectory: 'improving' }, milestones: [],
  } })
  const first = render(<Journey />)
  await screen.findByText('Timeline ready')
  expect(vi.mocked(api.get).mock.calls.map(([url]) => url)).toEqual([
    '/api/v1/journey', '/api/v1/journey/milestones',
  ])
  first.unmount()
  const second = render(<Journey />)
  expect(screen.getByText('Timeline ready')).toBeInTheDocument()
  expect(second.container.querySelector('.page-loading')).toBeNull()
  await act(async () => {})
  expect(api.get).toHaveBeenCalledTimes(2)
  fireEvent.change(screen.getByText('2+').closest('select')!, { target: { value: '2' } })
  await screen.findByText('Timeline ready')
  expect(api.get).toHaveBeenCalledTimes(3)
  expect(api.get).toHaveBeenLastCalledWith('/api/v1/journey/milestones', { params: { min_significance: 2 } })
})
