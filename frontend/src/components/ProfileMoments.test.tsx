import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import ProfileMoments from './ProfileMoments'
import { getProfileMoments } from '../services/communityApi'

vi.mock('../services/communityApi', () => ({ getProfileMoments: vi.fn() }))

it('lists the latest firsts and opens the clip of the one tapped', async () => {
  vi.mocked(getProfileMoments).mockResolvedValue({ items: [
    { dive_id: 4310, kind: 'first_dive', dive_code: '107B', height: '3m', dive_datetime: '2026-12-16T19:18:22Z' },
  ] })
  render(<MemoryRouter initialEntries={['/users/23']}><Routes>
    <Route path="/users/:id" element={<ProfileMoments userId={23} />} />
    <Route path="/dives" element={<p>clip page</p>} />
  </Routes></MemoryRouter>)
  await userEvent.click(await screen.findByRole('button', { name: /107B/ }))
  expect(await screen.findByText('clip page')).toBeInTheDocument()
})

it('shows nothing while there is no first', async () => {
  vi.mocked(getProfileMoments).mockResolvedValue({ items: [] })
  const { container } = render(<MemoryRouter><ProfileMoments userId={23} /></MemoryRouter>)
  await Promise.resolve()
  expect(container).toBeEmptyDOMElement()
})
