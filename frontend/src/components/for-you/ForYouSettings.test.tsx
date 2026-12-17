import React from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import ForYouSettings from './ForYouSettings'
import { api } from '../../services/api'

vi.mock('../../services/api', () => ({ API_URL: '', api: { get: vi.fn(), put: vi.fn(), delete: vi.fn() } }))

function Toggle({ checked, onChange, label, disabled }: { checked: boolean; onChange: () => void; label: string; disabled?: boolean }) {
  return <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled} onClick={onChange} />
}

beforeEach(() => {
  vi.mocked(api.get).mockResolvedValue({ data: { recommend_my_dives: true } })
  vi.mocked(api.put).mockImplementation(async (_url, body) => ({ data: body }))
  vi.mocked(api.delete).mockResolvedValue({ data: null, status: 204 })
})

it('turns off recommending my dives', async () => {
  render(<ForYouSettings Toggle={Toggle} />)
  const toggle = screen.getByRole('switch', { name: 'Recommend my dives' })
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).toHaveAttribute('aria-checked', 'true')
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'))
  expect(api.put).toHaveBeenCalledWith('/api/v1/reels/preferences', { recommend_my_dives: false })
})

it('puts the switch back when saving fails', async () => {
  vi.mocked(api.put).mockRejectedValue(new Error('offline'))
  render(<ForYouSettings Toggle={Toggle} />)
  const toggle = screen.getByRole('switch', { name: 'Recommend my dives' })
  await waitFor(() => expect(toggle).toBeEnabled())
  fireEvent.click(toggle)
  expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t save')
  expect(toggle).toHaveAttribute('aria-checked', 'true')
})

it('resets the feed history after confirmation only', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  render(<ForYouSettings Toggle={Toggle} />)
  const reset = screen.getByRole('button', { name: 'Reset feed history' })
  fireEvent.click(reset)
  expect(api.delete).not.toHaveBeenCalled()
  fireEvent.click(reset)
  expect(await screen.findByRole('status')).toHaveTextContent('Feed history reset.')
  expect(api.delete).toHaveBeenCalledWith('/api/v1/reels/history')
  expect(confirm).toHaveBeenCalledTimes(2)
})
