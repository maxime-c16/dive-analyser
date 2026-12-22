import { expect, it } from 'vitest'
import { signInDestination } from './signInDestination'

it('returns to the page the visitor asked for', () => {
  expect(signInDestination({ search: '', state: { from: '/dives?clip=7&scope=all#x' } })).toBe('/dives?clip=7&scope=all#x')
  expect(signInDestination({ search: '?next=%2Fsessions%2Fshared%2F9', state: { from: '/dives' } })).toBe('/sessions/shared/9')
  expect(signInDestination({ search: '', state: null })).toBe('/')
})
it('never leaves the app', () => {
  for (const url of ['https://evil.test', '//evil.test', '/\\evil.test', 'javascript:alert(1)', '']) {
    expect(signInDestination({ search: `?next=${encodeURIComponent(url)}`, state: { from: url } })).toBe('/')
  }
})
