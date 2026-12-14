import { afterEach, expect, it, vi } from 'vitest'
import { clearIntentData } from './intentCache'
import { routeRead } from './routeRead'

afterEach(() => { clearIntentData(); vi.useRealTimers() })

it('shares a pending warm-up and renders fresh reads synchronously, then refreshes and expires', async () => {
  vi.useFakeTimers()
  const fetchData = vi.fn().mockResolvedValueOnce('first').mockResolvedValueOnce('second')
  const read = routeRead('session', fetchData)
  read.warm()
  await Promise.all([read.load(), read.load()])
  expect(read.peek()).toBe('first')
  await read.load()
  expect(fetchData).toHaveBeenCalledTimes(1)
  vi.advanceTimersByTime(15_001)
  const update = read.load()
  expect(read.peek()).toBe('first')
  await update
  expect(read.peek()).toBe('second')
  vi.advanceTimersByTime(60_001)
  expect(read.peek()).toBeUndefined()
})

it('does not repopulate after sign-out or a concurrent write', async () => {
  let finish!: (value: string) => void
  const old = routeRead('directory', () => new Promise<string>(resolve => { finish = resolve }))
  const pending = old.load()
  clearIntentData()
  const next = routeRead('directory', async () => 'current')
  expect(next.peek()).toBeUndefined()
  await next.load()
  finish('old')
  await pending
  expect(next.peek()).toBe('current')
})

it('retries a failed speculative read only once for waiting consumers', async () => {
  const fetchData = vi.fn().mockRejectedValueOnce(Error('offline')).mockResolvedValue('ok')
  const read = routeRead('shared', fetchData)
  read.warm()
  expect(await Promise.all([read.load(), read.load()])).toEqual(['ok', 'ok'])
  expect(fetchData).toHaveBeenCalledTimes(2)
})

it('bounds retained responses', async () => {
  for (let i = 0; i < 33; i++) await routeRead(String(i), async () => i).load()
  expect(routeRead('0', async () => 0).peek()).toBeUndefined()
})
