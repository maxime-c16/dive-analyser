import { defineConfig, devices } from '@playwright/test'
/** Fully local: synthesized media, mocked API, and the player's page built by vite.playback.config.ts. */
const baseURL = process.env.PLAYBACK_BASE_URL || 'http://127.0.0.1:5175'
export default defineConfig({
  testDir: './e2e/tests', testMatch: ['progressivePlayback.spec.ts', 'playButtonStates.spec.ts'],
  globalSetup: './e2e/fixtures/playbackMedia.ts',
  // --workers=2 then also splits a file.
  fullyParallel: true, workers: 1, timeout: 45_000, expect: { timeout: 15_000 },
  // About 1 run in 400 is too slow on GitHub's shared Macs, and the specs time
  // the player. A spec that needed its second try is listed as "flaky".
  retries: process.env.GITHUB_ACTIONS ? 1 : 0,
  webServer: process.env.PLAYBACK_BASE_URL ? undefined
    : { command: 'npx vite build --config vite.playback.config.ts && npx vite preview --config vite.playback.config.ts --host 127.0.0.1 --port 5175 --strictPort', url: `${baseURL}/e2e/fixtures/playback-regression.html`, reuseExistingServer: false },
  use: {
    baseURL,
    // No DOM snapshot per action: the specs read the player ten times a second,
    // and time it.
    trace: { mode: 'retain-on-failure', snapshots: false, screenshots: false }, screenshot: 'only-on-failure',
  },
  projects: [
    { name: 'webkit-desktop', use: { ...devices['Desktop Safari'] } },
    { name: 'webkit-mobile', use: { ...devices['iPhone 13'] } },
  ],
  reporter: [
    ['list'], ['json', { outputFile: 'test-results/playback-results.json' }],
    // ci/gate.sh reads this one to prove that every spec of its part ran.
    ...(process.env.PLAYBACK_JUNIT ? [['junit', { outputFile: process.env.PLAYBACK_JUNIT }] as const] : []),
  ],
  outputDir: 'test-results/playback',
})
