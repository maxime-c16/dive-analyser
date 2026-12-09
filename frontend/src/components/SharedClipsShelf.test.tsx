import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'
import SharedClipsShelf from './SharedClipsShelf'
import * as triageApi from '../services/clipTriageApi'

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { user_id: 5, role: 'friend', divers: [], features: { shared_sessions: true } } }),
}))

const clip: triageApi.SharedClip = {
  id: 7, session_id: 118, session_date: '2026-11-25', session_title: null,
  diver_id: 1, diver_name: 'Maxime', sync_partner_name: null,
  dive_code: null, height: null, platform_type: null, duration_s: 12,
  preview_url: '/api/v1/clip-triage/candidates/7/preview', poster_url: '/poster',
  download_url: '/api/v1/clip-triage/candidates/7/download',
  waiting_for: 'details', rated: false, shared_at: '2026-11-26T08:00:00Z',
}

beforeEach(() => {
  vi.restoreAllMocks()
})

it('stays hidden with nothing sent', async () => {
  const list = vi.spyOn(triageApi, 'listSharedClips').mockResolvedValue({ items: [], total: 0 })
  const { container } = render(<SharedClipsShelf />)
  await waitFor(() => expect(list).toHaveBeenCalled())
  expect(container).toBeEmptyDOMElement()
})

it('lets the diver add code and height, never a rating', async () => {
  vi.spyOn(triageApi, 'listSharedClips').mockResolvedValue({ items: [clip], total: 1 })
  const patch = vi.spyOn(triageApi, 'patchSharedClip').mockResolvedValue({
    ...clip, dive_code: '105B', height: '3m', platform_type: 'springboard', waiting_for: 'rating',
  })
  const user = userEvent.setup()
  render(<SharedClipsShelf />)
  expect(await screen.findByRole('heading', { name: /Waiting 1/ })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Download clip' })).toHaveAttribute('href', clip.download_url)
  expect(screen.getAllByRole('combobox')).toHaveLength(1)
  expect(screen.getAllByRole('textbox')).toHaveLength(1)

  await user.type(screen.getByRole('textbox', { name: 'Code & Height' }), '105b')
  await user.selectOptions(screen.getByRole('combobox'), 'springboard:3m')
  await user.click(screen.getByRole('button', { name: 'Save' }))
  expect(patch).toHaveBeenCalledWith(7, { dive_code: '105B', height: '3m', platform_type: 'springboard' })
  expect(await screen.findByText('Waiting for the rating')).toBeInTheDocument()
})
