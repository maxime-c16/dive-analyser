import { expect } from '@playwright/test'

/**
 * `expect.poll` that looks often. Playwright's default backs off to once a
 * second, which adds up over the dozens of player states these specs wait for.
 */
export const poll = <T>(read: () => T | Promise<T>, options: { timeout?: number } = {}) =>
  expect.poll(read, { intervals: [100], ...options })

/** ci/gate.sh builds and serves the page while Playwright and WebKit start. */
export async function pageServed(url: string) {
  await expect.poll(() => fetch(url).then(response => response.ok, () => false), { intervals: [100], timeout: 60_000 }).toBe(true)
}
