import { act, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../services/api'
import { clearIntentData } from '../services/intentCache'
import { warmNavigationData } from '../services/navigationData'
import Analytics from './Analytics'

vi.mock('../services/api', () => ({ api: { get: vi.fn() } }))
vi.mock('../navigation/mobileShellActions', () => ({ MobileShellActions: () => null }))
vi.mock('recharts', async importOriginal => ({
  ...await importOriginal<typeof import('recharts')>(), ResponsiveContainer: () => null,
}))
afterEach(() => { clearIntentData(); vi.resetAllMocks() })

it('shows shared dashboard charts immediately while only trends are pending', async () => {
  vi.mocked(api.get).mockResolvedValue({ data: [] })
  await act(async () => warmNavigationData('/dashboard', 'all'))
  vi.mocked(api.get).mockClear().mockImplementation(() => new Promise(() => {}))
  const view = render(<Analytics />)
  expect(screen.getByRole('heading', { level: 1 })).toBeVisible()
  expect(view.container.querySelector('.app-chart')).toBeInTheDocument()
  expect(api.get).toHaveBeenCalledTimes(1)
  expect(vi.mocked(api.get).mock.calls[0][0]).toBe('/api/v1/analytics/trending?limit=10')
})
