import { api } from './api'

export type AutosaveState = {
  available: boolean
  enabled: boolean
  pending: number
  shortcut: { linked: boolean; created_at?: string | null; last_used_at?: string | null }
}
export type PendingClip = { id: number; name: string; url: string }

/** One share sheet: a few clips, and not more than the phone can hold in memory. */
export const SHARE_MAX_FILES = 5
export const SHARE_MAX_BYTES = 200 * 1024 * 1024
/** A Shortcut that ran recently saves the clips itself: the app stops asking. */
export const SHORTCUT_ACTIVE_MS = 48 * 60 * 60 * 1000

export async function getAutosave(): Promise<AutosaveState> {
  return (await api.get('/api/v1/photos-autosave')).data
}

export async function setAutosave(enabled: boolean): Promise<AutosaveState> {
  return (await api.put('/api/v1/photos-autosave', { enabled })).data
}

export async function listPending(limit = SHARE_MAX_FILES): Promise<{ pending: number; clips: PendingClip[] }> {
  return (await api.get('/api/v1/photos-autosave/pending', { params: { limit } })).data
}

export async function reportSaved(diveIds: number[]): Promise<AutosaveState & { saved: number }> {
  return (await api.post('/api/v1/photos-autosave/saved', { dive_ids: diveIds })).data
}

export async function createShortcutLink(): Promise<AutosaveState & { url: string }> {
  return (await api.post('/api/v1/photos-autosave/shortcut-link')).data
}

export async function deleteShortcutLink(): Promise<AutosaveState> {
  return (await api.delete('/api/v1/photos-autosave/shortcut-link')).data
}

export function canShareFiles(): boolean {
  return typeof navigator !== 'undefined' && typeof navigator.canShare === 'function' && typeof navigator.share === 'function'
}

export function shortcutActive(state: AutosaveState | null, now = Date.now()): boolean {
  const used = state?.shortcut.last_used_at
  return !!used && now - Date.parse(used) < SHORTCUT_ACTIVE_MS
}

export type PreparedBatch = { files: File[]; ids: number[]; skipped: number }

/**
 * Fetch the next clips as files for one share sheet. Clips that cannot be
 * fetched yet (video still being prepared) are skipped and stay pending.
 */
export async function prepareBatch(clips: PendingClip[], fetcher: typeof fetch = fetch): Promise<PreparedBatch> {
  const files: File[] = []
  const ids: number[] = []
  let bytes = 0
  let skipped = 0
  for (const clip of clips) {
    if (files.length >= SHARE_MAX_FILES) break
    try {
      const response = await fetcher(`${clip.url}?for_share=true`, { credentials: 'same-origin' })
      if (!response.ok) { skipped += 1; continue }
      const blob = await response.blob()
      if (!blob.type.startsWith('video/')) { skipped += 1; continue }
      if (files.length > 0 && bytes + blob.size > SHARE_MAX_BYTES) break
      const suffix = blob.type.includes('quicktime') ? 'mov' : blob.type.includes('webm') ? 'webm' : 'mp4'
      const name = /filename="(dive-[\w.-]+)"/.exec(response.headers.get('content-disposition') || '')?.[1]
        || clip.name.replace(/\.\w+$/, `.${suffix}`)
      files.push(new File([blob], name, { type: blob.type }))
      ids.push(clip.id)
      bytes += blob.size
    } catch {
      skipped += 1
    }
  }
  if (files.length && !navigator.canShare({ files })) throw new Error('unsupported')
  return { files, ids, skipped }
}
