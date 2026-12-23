import { expect } from '@playwright/test'

/**
 * `expect.poll` that looks often. Playwright's default backs off to once a
 * second, which adds up over the dozens of player states these specs wait for.
 */
export const poll = <T>(read: () => T | Promise<T>, options: { timeout?: number } = {}) =>
  expect.poll(read, { intervals: [50, 100], ...options })
