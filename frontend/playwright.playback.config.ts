import { defineConfig, devices } from '@playwright/test'
/** Fully local: synthesized media, mocked API, and the player's page built by vite.playback.config.ts. */
const baseURL = process.env.PLAYBACK_BASE_URL || 'http://127.0.0.1:5175'
const vite = (command: string) => `npx vite ${command} --config vite.playback.config.ts`
export default defineConfig({
  testDir: './e2e/tests', testMatch: ['progressivePlayback.spec.ts', 'playButtonStates.spec.ts'],
  globalSetup: './e2e/fixtures/playbackMedia.ts',
  workers: 1, timeout: 45_000, expect: { timeout: 15_000 },
  webServer: process.env.PLAYBACK_BASE_URL ? undefined
    : { command: `${process.env.PLAYBACK_PAGE_BUILT ? '' : `${vite('build')} && `}${vite('preview')} --host 127.0.0.1 --port 5175 --strictPort`, url: `${baseURL}/e2e/fixtures/playback-regression.html`, reuseExistingServer: false },
  use: { baseURL, trace: 'retain-on-failure' },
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
