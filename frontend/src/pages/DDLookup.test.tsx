import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import DDLookup, { parseDiveQuery } from './DDLookup'
import { api } from '../services/api'

vi.mock('../services/api', () => ({ api: { get: vi.fn() } }))

const TABLE = {
  reference_id: 'test', heights: ['1m', '3m', '5m', '7.5m', '10m'],
  dives: {
    '107B': { '1m': 3.3, '3m': 3.1, '5m': 3.3, '7.5m': 3.1, '10m': 3.0 },
    '107C': { '1m': 3.0, '3m': 2.8, '5m': 3.0, '7.5m': 2.8, '10m': 2.7 },
    '626C': { '5m': 3.5, '7.5m': 3.1, '10m': 3.3 },
  },
}

beforeEach(() => {
  localStorage.clear()
  vi.mocked(api.get).mockResolvedValue({ data: TABLE })
})

it('reads codes the way divers write them', () => {
  expect(parseDiveQuery('107b')).toEqual({ number: '107', position: 'B', height: null })
  expect(parseDiveQuery('107 B')).toEqual({ number: '107', position: 'B', height: null })
  expect(parseDiveQuery('5253b 3m')).toEqual({ number: '5253', position: 'B', height: '3m' })
  expect(parseDiveQuery('109c 7,5m')).toEqual({ number: '109', position: 'C', height: '7.5m' })
  expect(parseDiveQuery('107')).toEqual({ number: '107', position: null, height: null })
  expect(parseDiveQuery('salto')).toBeNull()
})

it('shows B and C side by side for a number, at the chosen height', async () => {
  render(<MemoryRouter><DDLookup /></MemoryRouter>)
  await userEvent.type(screen.getByRole('textbox'), '107')
  const b = await screen.findByRole('region', { name: '107B' })
  expect(b.querySelector('.dd-lookup-dd')?.textContent).toMatch(/^3[.,]1$/)
  expect(screen.getByRole('region', { name: '107C' }).querySelector('.dd-lookup-dd')?.textContent).toMatch(/^2[.,]8$/)
})

it('says plainly when a dive is not defined at a height, and works offline from the kept table', async () => {
  render(<MemoryRouter initialEntries={['/dd?code=626C&height=3m']}><DDLookup /></MemoryRouter>)
  expect(await screen.findByText(/(Non défini à|Not defined from) 3 m/)).toBeInTheDocument()
  // Next visit without network: the table kept on the device still answers.
  vi.mocked(api.get).mockRejectedValue(new Error('offline'))
  const { unmount } = render(<MemoryRouter initialEntries={['/dd?code=107B&height=10m']}><DDLookup /></MemoryRouter>)
  const regions = screen.getAllByRole('region', { name: '107B' })
  expect(regions[regions.length - 1].querySelector('.dd-lookup-dd')?.textContent).toMatch(/^3[.,]0$/)
  unmount()
})
