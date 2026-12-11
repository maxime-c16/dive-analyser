export type DownloadClip = { id: number; name: string; url: string; light_url?: string }
export type DownloadQuality = 'original' | 'light'
let downloadSequence = 0

export const BATCH_WAVE_SIZE = 4
export const BATCH_ITEM_GAP_MS = 1000
export const BATCH_WAVE_PAUSE_MS = 6000

/** Pacing between hidden-iframe downloads so browsers do not drop large batches. */
export function batchDelayMs(dispatchedCount: number): number {
  return dispatchedCount > 0 && dispatchedCount % BATCH_WAVE_SIZE === 0
    ? BATCH_WAVE_PAUSE_MS
    : BATCH_ITEM_GAP_MS
}

export function clipDownloadUrl(id: number, quality: DownloadQuality = 'original'): string {
  return quality === 'light'
    ? `/api/v1/dives/${id}/download?quality=light`
    : `/api/v1/dives/${id}/download`
}

/** Browser-managed transfer: no video blobs, ZIP jobs or signed URLs in state. */
export function startClipDownload(clip: DownloadClip): void {
  startBrowserDownload(clip.url, clip.name)
}

export function startBrowserDownload(url: string, filename?: string): void {
  const link = document.createElement('a')
  link.href = url
  if (filename) link.download = filename
  const frame = document.createElement('iframe')
  frame.name = `clip-download-${++downloadSequence}`
  frame.hidden = true
  frame.title = 'Video download'
  document.body.appendChild(frame)
  link.target = frame.name
  // Attachment responses transfer through the browser's download manager.
  setTimeout(() => frame.remove(), 300_000)
  link.referrerPolicy = 'no-referrer'
  document.body.appendChild(link)
  link.click()
  link.remove()
}

/** Server cap on ids per manifest request. */
export const CLAIM_MANIFEST_PAGE = 500

/** Download links for clips a claim link just accepted, paged for large claims. */
export async function claimedDownloadClips(diveIds: number[]): Promise<DownloadClip[]> {
  const clips: DownloadClip[] = []
  for (let start = 0; start < diveIds.length; start += CLAIM_MANIFEST_PAGE) {
    const response = await fetch('/api/v1/deposits/download-manifest', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dive_ids: diveIds.slice(start, start + CLAIM_MANIFEST_PAGE) }),
    })
    if (!response.ok) throw new Error('Could not list clips')
    const data: { clips?: DownloadClip[] } = await response.json()
    if (Array.isArray(data.clips)) clips.push(...data.clips)
  }
  return clips
}

export async function saveDownloadBatch(batchId: string, diverId: number): Promise<DownloadClip[]> {
  const clips: DownloadClip[] = []
  let offset: number | null = 0
  do {
    const response = await fetch(`/api/v1/deposits/batches/${encodeURIComponent(batchId)}/save-download?diver_id=${diverId}&offset=${offset}`, {
      method: 'POST', credentials: 'same-origin',
    })
    if (!response.ok) throw new Error('Could not save clips')
    // Acceptance commits before the manifest returns. Returning to a recently
    // visited library must fetch these newly accepted clips immediately.
    clearLibraryCache()
    clearIntentData()
    const data: { clips: DownloadClip[]; next_offset: number | null } = await response.json()
    clips.push(...data.clips)
    offset = data.next_offset
  } while (offset !== null)
  return clips
}
import { clearLibraryCache } from './libraryCache'
import { clearIntentData } from './intentCache'
