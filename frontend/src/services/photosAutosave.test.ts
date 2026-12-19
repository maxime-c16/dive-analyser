import { beforeEach, expect, it, vi } from 'vitest'
import { api } from './api'
import { getAutosave, reportSaved } from './photosAutosave'

vi.mock('./api', () => ({ api: { get: vi.fn(), post: vi.fn() } }))

beforeEach(() => {
  vi.mocked(api.get).mockReset().mockResolvedValue({ data: { pending: 0 } })
  vi.mocked(api.post).mockReset()
  localStorage.clear()
})

it('keeps a lost confirmation and sends it before the next state read', async () => {
  vi.mocked(api.post).mockRejectedValueOnce(new Error('offline'))
  await expect(reportSaved([7, 8])).rejects.toThrow('offline')
  vi.mocked(api.post).mockRejectedValueOnce(new Error('still offline'))
  await getAutosave()
  vi.mocked(api.post).mockResolvedValueOnce({ data: {} })
  await getAutosave()
  expect(api.post).toHaveBeenLastCalledWith('/api/v1/photos-autosave/saved', { dive_ids: [7, 8] })
  await getAutosave()
  expect(api.post).toHaveBeenCalledTimes(3)
})
