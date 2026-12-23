import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

/**
 * The page the playback specs open (playwright.playback.config.ts), bundled
 * once and served as static files. The dev server sends a file per module,
 * hundreds of them, again for every test, and WebKit decodes the clips in
 * software on the same few CPUs.
 *
 * It stays a development build (React's dev checks, StrictMode's double
 * mount), like the dev server's.
 */
process.env.NODE_ENV = 'development'

export default defineConfig({
  mode: 'development',
  plugins: [react()],
  build: {
    outDir: 'test-results/playback-page',
    emptyOutDir: true,
    minify: false,
    reportCompressedSize: false,
    rollupOptions: { input: 'e2e/fixtures/playback-regression.html' },
  },
})
