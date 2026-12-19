import { afterEach, expect, it } from 'vitest'
import { canGoBackInApp } from './historyBack'

afterEach(() => window.history.replaceState(null, '', '/'))

it('goes back only when an in-app page sits behind this one', () => {
  window.history.replaceState({ idx: 0 }, '', '/dives?clip=2')
  expect(canGoBackInApp()).toBe(false)
  window.history.replaceState({ idx: 3 }, '', '/dives?clip=2')
  expect(canGoBackInApp()).toBe(true)
  window.history.replaceState(null, '', '/dives?clip=2')
  expect(canGoBackInApp()).toBe(false)
})

it('a page restored from the mobile tab bar has another tab behind it, not its parent', () => {
  window.history.replaceState({ idx: 3 }, '', '/users/5')
  expect(canGoBackInApp({ mobileTabRestore: 0 })).toBe(false)
  expect(canGoBackInApp({ codeDiverOpened: true })).toBe(true)
})
