import { defineConfig, mergeConfig } from 'vite'
import base from './vite.config'

/**
 * Dev server of the playback specs (playwright.playback.config.ts): the same
 * app and plugins, set up to load one page many times on a small CI machine.
 * The player decodes video in software there, so spare CPU is what keeps the
 * timings honest.
 */
const config = mergeConfig(base, defineConfig({
  cacheDir: 'node_modules/.vite-playback',
  // Nothing is edited during a run: no polling of the tree, no HMR socket.
  server: { watch: null, hmr: false, warmup: { clientFiles: ['./e2e/fixtures/playback-regression.tsx'] } },
  // Scan this page alone. Every dependency is bundled before the first load,
  // so none is discovered midway, which would reload the page under a test.
  optimizeDeps: { entries: ['e2e/fixtures/playback-regression.html'] },
}))
// The base config serves lucide-react as is: more than a thousand icon files per load.
config.optimizeDeps!.exclude = []

export default config
