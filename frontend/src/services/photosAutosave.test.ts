import { beforeEach, expect, it, vi } from 'vitest'
import { api } from './api'
import { getAutosave, listPending, reportSaved } from './photosAutosave'

vi.mock('./api', () => ({ api: { get: vi.fn(), post: vi.fn() } }))

beforeEach(() => {
  vi.mocked(api.get).mockReset().mockResolvedValue({ data: { pending: 0 } })
  vi.mocked(api.post).mockReset()
  localStorage.clear()
})

it('keeps a lost confirmation for its account and sends it before anything else', async () => {
  vi.mocked(api.post).mockRejectedValueOnce(new Error('offline'))
  await expect(reportSaved([7, 8], 1)).rejects.toThrow('offline')
  // Another account on the same phone never sends them.
  await getAutosave(2)
  expect(api.post).toHaveBeenCalledTimes(1)
  // Still offline: the clips already in Photos are not offered again.
  vi.mocked(api.post).mockRejectedValueOnce(new Error('still offline'))
  vi.mocked(api.get).mockResolvedValueOnce({ data: { pending: 3, clips: [7, 8, 9].map(id => ({ id, name: `${id}.mp4`, url: `/c/${id}` })) } })
  expect((await listPending(50, 1)).clips.map(clip => clip.id)).toEqual([9])
  vi.mocked(api.post).mockResolvedValueOnce({ data: {} })
  await getAutosave(1)
  expect(api.post).toHaveBeenLastCalledWith('/api/v1/photos-autosave/saved', { dive_ids: [7, 8] })
  await getAutosave(1)
  expect(api.post).toHaveBeenCalledTimes(3)
})
