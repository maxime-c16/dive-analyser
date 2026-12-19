import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import SessionDetectionControl from './SessionDetectionControl'

it('shows a running scan as a progress bar with time left and reports it to the gallery', () => {
  const onChange = vi.fn()
  render(
    <MemoryRouter>
      <SessionDetectionControl videoId={4} sessionId={2} onChange={onChange}
        initial={{ status: 'running', count: null, progress: 0.42, eta_seconds: 250 }} />
    </MemoryRouter>,
  )
  const bar = screen.getByRole('progressbar', { name: 'Detecting dives' })
  expect(bar).toHaveAttribute('aria-valuenow', '42')
  expect(screen.getByText(/5 min left/)).toBeInTheDocument()
  expect(onChange).toHaveBeenCalledWith(4, expect.objectContaining({ status: 'running' }))
})

it('shows a queued scan as waiting even if an older server returns a scan estimate', () => {
  render(
    <MemoryRouter>
      <SessionDetectionControl videoId={4} sessionId={2} initial={{ status: 'queued', count: null, eta_seconds: 30 }} />
    </MemoryRouter>,
  )
  expect(screen.getByRole('progressbar', { name: 'Detection queued' })).toHaveAttribute('aria-valuenow', '0')
  expect(screen.getByText(/Waiting for the scanner/)).toBeInTheDocument()
  expect(screen.queryByText(/30 sec left/)).not.toBeInTheDocument()
})

it('offers a retry when the camera view was not recognized', () => {
  render(
    <MemoryRouter>
      <SessionDetectionControl videoId={4} sessionId={2} initial={{ status: 'unsupported', count: null }} />
    </MemoryRouter>,
  )
  expect(screen.getByRole('status')).toHaveTextContent(/Camera view not recognized/)
  expect(screen.getByRole('button', { name: 'Try detection again' })).toBeInTheDocument()
})

it('shows how far DiverID is after the scan, with the time left and the time it ends', () => {
  render(
    <MemoryRouter>
      <SessionDetectionControl videoId={4} sessionId={2}
        initial={{ status: 'complete', count: 40, identity: { done: 10, total: 40, eta_seconds: 1200 } }} />
    </MemoryRouter>,
  )
  expect(screen.getByRole('progressbar', { name: 'DiverID · 10 of 40 clips' })).toHaveAttribute('aria-valuenow', '25')
  expect(screen.getByText(/20 min left · done around \d/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Review 40 proposals' })).toBeInTheDocument()
})
