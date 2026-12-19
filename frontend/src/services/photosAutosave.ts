import { api } from './api'

export type AutosaveState = {
  available: boolean
  enabled: boolean
  pending: number
  shortcut: { linked: boolean; created_at?: string | null; last_used_at?: string | null }
}
export type PendingClip = { id: number; name: string; url: string }

/** One share sheet for a whole session, within what a phone holds in memory. */
export const SHARE_MAX_FILES = 50
export const SHARE_MAX_BYTES = 500 * 1024 * 1024
/** Clips downloaded at once while preparing. */
export const PREPARE_CONCURRENCY = 3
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
 * Fetch the waiting clips as files for one share sheet, a few at a time.
 * Clips that cannot be fetched yet (video still being prepared) are skipped
 * and stay pending; the byte budget stops the batch, never the first clip.
 */
export async function prepareBatch(
  clips: PendingClip[],
  fetcher: typeof fetch = fetch,
  onProgress?: (done: number, total: number) => void,
  signal?: AbortSignal,
): Promise<PreparedBatch> {
  const files: File[] = []
  const ids: number[] = []
  let bytes = 0
  let skipped = 0
  let done = 0
  const wanted = clips.slice(0, SHARE_MAX_FILES)
  const load = async (clip: PendingClip): Promise<File | null> => {
    try {
      const response = await fetcher(`${clip.url}?for_share=true`, { credentials: 'same-origin', signal })
      if (!response.ok) return null
      const blob = await response.blob()
      if (!blob.type.startsWith('video/')) return null
      const suffix = blob.type.includes('quicktime') ? 'mov' : blob.type.includes('webm') ? 'webm' : 'mp4'
      const name = /filename="(dive-[\w.-]+)"/.exec(response.headers.get('content-disposition') || '')?.[1]
        || clip.name.replace(/\.\w+$/, `.${suffix}`)
      return new File([blob], name, { type: blob.type })
    } catch {
      return null
    } finally {
      done += 1
      onProgress?.(done, wanted.length)
    }
  }
  signal?.throwIfAborted()
  onProgress?.(0, wanted.length)
  outer: for (let start = 0; start < wanted.length; start += PREPARE_CONCURRENCY) {
    const chunk = wanted.slice(start, start + PREPARE_CONCURRENCY)
    const loaded = await Promise.all(chunk.map(load))
    signal?.throwIfAborted()
    for (let i = 0; i < chunk.length; i += 1) {
      const file = loaded[i]
      if (!file) { skipped += 1; continue }
      if (files.length > 0 && bytes + file.size > SHARE_MAX_BYTES) break outer
      files.push(file)
      ids.push(chunk[i].id)
      bytes += file.size
    }
  }
  if (files.length && !navigator.canShare({ files })) throw new Error('unsupported')
  return { files, ids, skipped }
}
