import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { useDiveSocial } from './useDiveSocial'
import { api } from '../../services/api'

vi.mock('../../services/api', () => ({ api: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }))

const social = { liked: false, like_count: 0, comment_count: 0, reactions: {} }

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.get).mockResolvedValue({ data: social })
})

it('a posted word counts as sent even when the refresh after it fails', async () => {
  const { result } = renderHook(() => useDiveSocial(5))
  await waitFor(() => expect(result.current.social).not.toBeNull())
  vi.mocked(api.post).mockResolvedValue({ data: {} })
  vi.mocked(api.get).mockRejectedValueOnce(new Error('offline'))
  let sent = false
  await act(async () => { sent = await result.current.say('le soleil 🤩') })
  expect(sent).toBe(true)
  expect(result.current.error).toBe('')
  expect(api.post).toHaveBeenCalledTimes(1)
})

it('a word the server refused can be sent again', async () => {
  const { result } = renderHook(() => useDiveSocial(5))
  await waitFor(() => expect(result.current.social).not.toBeNull())
  vi.mocked(api.post).mockRejectedValueOnce(new Error('500'))
  let sent = true
  await act(async () => { sent = await result.current.say('le soleil 🤩') })
  expect(sent).toBe(false)
  expect(result.current.error).not.toBe('')
})
