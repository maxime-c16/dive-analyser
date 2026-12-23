import { defineConfig, devices } from '@playwright/test'
/** Fully local: synthesized media, mocked API, Vite dev server. */
const baseURL = process.env.PLAYBACK_BASE_URL || 'http://127.0.0.1:5175'
export default defineConfig({
  testDir: './e2e/tests', testMatch: ['progressivePlayback.spec.ts', 'playButtonStates.spec.ts'],
  globalSetup: './e2e/fixtures/playbackMedia.ts',
  workers: 1, timeout: 45_000, expect: { timeout: 15_000 },
  webServer: process.env.PLAYBACK_BASE_URL ? undefined
    : { command: 'npx vite --config vite.playback.config.ts --host 127.0.0.1 --port 5175 --strictPort', url: baseURL, reuseExistingServer: false },
  use: { baseURL, trace: 'retain-on-failure' },
  projects: [
    { name: 'webkit-desktop', use: { ...devices['Desktop Safari'] } },
    { name: 'webkit-mobile', use: { ...devices['iPhone 13'] } },
  ],
  reporter: [['list'], ['json', { outputFile: 'test-results/playback-results.json' }]],
  outputDir: 'test-results/playback',
})
