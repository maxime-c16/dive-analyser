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
  saved: false, shared_at: '2026-11-26T08:00:00Z',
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

it('saves code and height into the library, then moves to the next clip', async () => {
  const second = { ...clip, id: 8, download_url: '/api/v1/clip-triage/candidates/8/download' }
  vi.spyOn(triageApi, 'listSharedClips').mockResolvedValue({ items: [clip, second], total: 2 })
  const patch = vi.spyOn(triageApi, 'patchSharedClip').mockImplementation(async (id, body) => ({
    ...clip, id, ...body, saved: true, in_library: true,
  }) as triageApi.SharedClip)
  const onAdded = vi.fn()
  const user = userEvent.setup()
  render(<SharedClipsShelf onAdded={onAdded} />)
  expect(await screen.findByRole('heading', { name: /Waiting 2/ })).toBeInTheDocument()
  expect(screen.getByText('Enter the code and height to add them to your library right away.')).toBeInTheDocument()
  // No rating here, and no picker that would close the iPhone keyboard.
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
  expect(screen.queryByText(/rating/i)).not.toBeInTheDocument()

  const [firstCode] = screen.getAllByRole('textbox', { name: 'Code' })
  expect(firstCode).toHaveAttribute('enterkeyhint', 'next')
  expect(firstCode).toHaveAttribute('autocorrect', 'off')
  await user.type(firstCode, '105b')
  // Code first, then a height tap saves at once.
  await user.click(screen.getAllByRole('button', { name: 'Springboard 3m' })[0])
  expect(patch).toHaveBeenCalledWith(7, { dive_code: '105B', height: '3m', platform_type: 'springboard' })
  expect(screen.getByRole('heading', { name: /Waiting 1/ })).toBeInTheDocument()
  const nextCode = screen.getByRole('textbox', { name: 'Code' })
  expect(nextCode).toHaveFocus()
  expect(nextCode).toHaveAttribute('enterkeyhint', 'done')
  expect(await screen.findByText('Added to your library')).toBeInTheDocument()
  expect(onAdded).toHaveBeenCalledTimes(1)

  // Same board as the last clip: the height is kept, Return saves.
  expect(screen.getByRole('button', { name: 'Springboard 3m' })).toHaveAttribute('aria-pressed', 'true')
  await user.type(nextCode, '201c{Enter}')
  expect(patch).toHaveBeenLastCalledWith(8, { dive_code: '201C', height: '3m', platform_type: 'springboard' })
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
})

it('puts the clip back when saving fails', async () => {
  vi.spyOn(triageApi, 'listSharedClips').mockResolvedValue({ items: [clip], total: 1 })
  vi.spyOn(triageApi, 'patchSharedClip').mockRejectedValue(new Error('offline'))
  const user = userEvent.setup()
  render(<SharedClipsShelf />)
  const code = await screen.findByRole('textbox', { name: 'Code' })
  await user.type(code, '105b')
  await user.click(screen.getByRole('button', { name: 'Platform 10m' }))
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  expect(screen.getByRole('textbox', { name: 'Code' })).toHaveValue('105B')
  expect(screen.getByRole('button', { name: 'Platform 10m' })).toHaveAttribute('aria-pressed', 'true')
})
