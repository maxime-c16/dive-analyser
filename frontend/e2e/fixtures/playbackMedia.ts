import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { webkit } from '@playwright/test'

/**
 * Playwright global setup for the playback specs: synthesize the two clips
 * they stream, so the suite runs from a fresh clone. Both are 5 s with
 * picture and sound, portrait like phone footage of a dive (Auto climbs to HQ
 * when a clip loops, so a longer one only makes the specs wait):
 * - preview.mp4: 720×1280 H.264 at ~1.1 Mbps + AAC, the proxy rendition;
 * - original.mov: 1080×1920 H.264 + AAC, served as the HQ derivative and
 *   original (the specs tell HQ from the proxy by its 1080 px width).
 *
 * PLAYBACK_PREVIEW_FILE / PLAYBACK_ORIGINAL_FILE still select real footage.
 */
const SECONDS = 5
const DIR = path.resolve('test-results/playback-media')

const CLIPS = {
  PLAYBACK_PREVIEW_FILE: { file: 'preview.mp4', size: '720x1280', video: ['-b:v', '1100k', '-maxrate', '1100k', '-bufsize', '2200k'] },
  PLAYBACK_ORIGINAL_FILE: { file: 'original.mov', size: '1080x1920', video: ['-b:v', '4000k', '-maxrate', '4000k', '-bufsize', '8000k'] },
} as const

function synthesize(target: string, size: string, video: readonly string[]) {
  const partial = `${target}.partial${path.extname(target)}`
  execFileSync('ffmpeg', [
    '-y', '-v', 'error',
    '-f', 'lavfi', '-i', `testsrc2=size=${size}:rate=30:duration=${SECONDS}`,
    '-f', 'lavfi', '-i', `sine=frequency=440:sample_rate=48000:duration=${SECONDS}`,
    '-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', 'high', '-pix_fmt', 'yuv420p', '-g', '60', ...video,
    '-c:a', 'aac', '-b:a', '128k', '-shortest', '-movflags', '+faststart',
    partial,
  ], { stdio: 'inherit' })
  fs.renameSync(partial, target)
}

/**
 * Play each clip once before the first spec: on a fresh machine the first
 * video WebKit decodes starts late, and the specs time what a viewer waits for.
 */
async function warmUp(clips: string[]) {
  const browser = await webkit.launch()
  const page = await browser.newPage()
  for (const clip of clips) {
    await page.goto(`file://${clip}`)
    await page.waitForFunction(() => {
      const video = document.querySelector('video')!
      if (video.paused) { video.muted = true; void video.play() }
      return video.currentTime > 0.2
    }, undefined, { polling: 50 })
  }
  await browser.close()
}

export default async function playbackMedia(): Promise<void> {
  fs.mkdirSync(DIR, { recursive: true })
  for (const [variable, clip] of Object.entries(CLIPS)) {
    if (process.env[variable]) continue
    const target = path.join(DIR, clip.file)
    if (!fs.existsSync(target)) synthesize(target, clip.size, clip.video)
    process.env[variable] = target
  }
  await warmUp(Object.keys(CLIPS).map(variable => process.env[variable]!))
}
