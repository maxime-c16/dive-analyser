import { afterEach, expect, it, vi } from 'vitest'
import { communityDirectory, uploadAvatar } from './communityApi'

afterEach(() => { communityDirectory.invalidate(); vi.restoreAllMocks() })

it('sends the avatar as raw image bytes so the server can limit it before parsing', async () => {
  const file = new File(['image bytes'], 'avatar.png', { type: 'image/png' })
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue({ ok: true, status: 200, json: async () => ({ user_id: 1, avatar_url: '/avatar' }) } as Response)
  await uploadAvatar(file)
  expect(fetchMock).toHaveBeenCalledWith('/api/v1/users/me/avatar', {
    credentials: 'same-origin', method: 'PUT', headers: { 'Content-Type': 'image/png' }, body: file,
  })
})

it('discards a directory read that started during an avatar write', async () => {
  const page = { items: [], next_after: null }
  const reply = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
  let finishWrite!: (response: Response) => void
  let finishStaleRead!: (response: Response) => void
  vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(reply(page))
    .mockImplementationOnce(() => new Promise(resolve => { finishWrite = resolve }))
    .mockImplementationOnce(() => new Promise(resolve => { finishStaleRead = resolve }))
    .mockResolvedValueOnce(reply({ ...page, totals: { members: 0 } }))

  await communityDirectory.load()
  const write = uploadAvatar(new File(['image'], 'avatar.png'))
  expect(communityDirectory.peek()).toBeUndefined()
  const stale = communityDirectory.load()
  finishWrite(reply({ user_id: 1, avatar_url: '/new-avatar' }))
  await write
  finishStaleRead(reply(page))
  await stale
  expect(communityDirectory.peek()).toBeUndefined()
  expect(await communityDirectory.load()).toHaveProperty('totals.members', 0)
})
