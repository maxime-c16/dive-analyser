import type { RotationEntry } from '../components/session-video/diverRotation'
import { api } from './api'
import { clearLibraryCache } from './libraryCache'

export type ClipTriageSessionCounts = {
  pending: number
  kept: number
  incomplete: number
  rejected: number
  total: number
  latest_detector: string | null
  latest_version: string | null
}

export type ClipTriageSessionSummary = {
  session_id: number
  date: string
  title: string | null
  pending: number
  incomplete: number
  extracting: number
  published: number
  rejected: number
}

export type ClipTriageSummary = {
  can_manage: boolean
  pending_count: number
  incomplete_count: number
  extracting_count: number
  published_count: number
  rejected_count: number
  sessions: ClipTriageSessionSummary[]
  sessions_total?: number
  sessions_has_more?: boolean
  sessions_next_offset?: number | null
}

export type TriageDiver = {
  id: number
  display_name: string
  is_own: boolean
  has_account: boolean
  suggested: boolean
}

export type ClipApparatus = 'springboard' | 'platform'
export type ClipModifier = 'DB' | 'HU' | 'SD'

export type ClipCandidate = {
  id: number
  session_video_id: number
  session_id: number | null
  session_date: string | null
  session_title: string | null
  video_filename: string
  video_duration_seconds: number | null
  video_codec_string: string | null
  video_audio_codec_string: string | null
  video_color_transfer: string | null
  video_play_url: string
  video_download_url: string
  video_poster_url: string
  start_s: number
  end_s: number
  trimmed_start_s: number | null
  trimmed_end_s: number | null
  effective_start_s: number
  effective_end_s: number
  duration_s: number
  /** Timestamp the detector fired at; null for manual/interval candidates. */
  detection_s?: number | null
  /** Small review render of [preview_start_s, preview_end_s]; null until the Mac agent made it. */
  preview_url?: string | null
  preview_start_s?: number | null
  preview_end_s?: number | null
  /** Session clock for diver-rotation suggestions (assignment queue only). */
  rotation_key?: string
  rotation_t?: number
  confidence: number | null
  detector_label: string | null
  detector_name: string | null
  detector_version: string | null
  triage_status: 'pending' | 'kept' | 'rejected'
  reject_reason: string | null
  skipped_at: string | null
  diver_id: number | null
  diver_name: string | null
  sync_partner_id?: number | null
  sync_partner_name?: string | null
  dive_code: string | null
  height: string | null
  platform_type?: ClipApparatus | null
  performance: string | null
  phase1_performance: string | null
  phase2_performance: string | null
  /** Synchro only: the partner's own letter (the primary diver's is `performance`). */
  partner_performance?: string | null
  modifiers?: ClipModifier[]
  notes: string | null
  visibility: 'private' | 'public'
  metadata_complete: boolean
  publish_requested: boolean
  extraction_status: 'none' | 'queued' | 'claimed' | 'extracting' | 'ready' | 'published' | 'failed'
  extraction_error: string | null
  cut_revision: number
  dive_id: number | null
  can_edit_published_details?: boolean
  published_at: string | null
  updated_at: string | null
}

export type ClipRunInfo = {
  id: number
  session_video_id: number
  detector_name: string
  detector_version: string
  submitted_count: number
  created_count: number
  deduped_count: number
  kept_matches: number
  rejected_matches: number
  pending_matches: number
  precision: number | null
  recall: number | null
  created_at: string
}

export type CandidatePatch = {
  published_dive_id?: number
  triage_status?: 'pending' | 'kept' | 'rejected'
  reject_reason?: 'false_positive' | 'duplicate' | 'incomplete' | 'other'
  skip?: boolean
  confirm_publish?: boolean
  trimmed_start_s?: number | null
  trimmed_end_s?: number | null
  diver_id?: number | null
  sync_partner_id?: number | null
  additional_diver_ids?: number[]
  dive_code?: string | null
  height?: string | null
  platform_type?: ClipApparatus | null
  performance?: string | null
  phase1_performance?: string | null
  phase2_performance?: string | null
  partner_performance?: string | null
  modifiers?: ClipModifier[]
  notes?: string | null
  visibility?: 'private' | 'public'
}

export async function getClipTriageSummary(signal?: AbortSignal): Promise<ClipTriageSummary> {
  const { data } = await api.get<ClipTriageSummary>('/api/v1/clip-triage/summary', { signal })
  return data
}

export type ReviewPace = Partial<Record<'pending' | 'incomplete', Partial<Record<'mobile' | 'desktop', number>>>>

export async function getClipTriageReviewPace(signal: AbortSignal): Promise<ReviewPace> {
  const { data } = await api.get<ReviewPace>('/api/v1/clip-triage/review-pace', { signal })
  return data
}

export async function listClipTriageSessions(
  params: { q?: string; limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<{
  items: ClipTriageSessionSummary[]
  total: number
  has_more: boolean
  next_offset: number | null
}> {
  const clean: Record<string, string | number> = {}
  if (params.q && params.q.trim()) clean.q = params.q.trim()
  if (params.limit != null) clean.limit = params.limit
  if (params.offset != null) clean.offset = params.offset
  const { data } = await api.get('/api/v1/clip-triage/sessions', { params: clean, signal })
  return data
}

export async function listClipTriageCandidates(
  params: {
    tab?: 'pending' | 'incomplete' | 'recent' | 'all'
    session_id?: number | null
    session_video_id?: number | null
    diver_id?: number | null
    chronological?: boolean
    group_by_diver?: boolean
    limit?: number
    offset?: number
    exclude_ids?: number[]
    cursor?: string | null
  },
  signal?: AbortSignal,
): Promise<{
  items: ClipCandidate[]
  /** Exact count for this tab + session + diver scope, before paging. */
  total?: number
  has_more: boolean
  next_offset: number | null
  next_cursor?: string | null
  divers: TriageDiver[]
  divers_total?: number
  divers_has_more?: boolean
  /** Assigned clips around the page, on the same clocks as `rotation_key`/`rotation_t`. */
  rotation?: RotationEntry[]
}> {
  const clean: Record<string, string | number> = {}
  if (params.tab) clean.tab = params.tab
  if (params.session_id != null) clean.session_id = params.session_id
  if (params.session_video_id != null) clean.session_video_id = params.session_video_id
  if (params.diver_id != null) clean.diver_id = params.diver_id
  if (params.chronological) clean.chronological = 'true'
  if (params.group_by_diver) clean.group_by_diver = 'true'
  if (params.limit != null) clean.limit = params.limit
  if (params.cursor) {
    clean.cursor = params.cursor
  } else {
    if (params.offset != null) clean.offset = params.offset
    if (params.exclude_ids && params.exclude_ids.length > 0) {
      clean.exclude_ids = params.exclude_ids.slice(0, 100).join(',')
    }
  }
  const { data } = await api.get('/api/v1/clip-triage/candidates', { params: clean, signal })
  return data
}

export async function listClipTriageDivers(
  params: {
    q?: string
    session_id?: number | null
    limit?: number
    offset?: number
  },
  signal?: AbortSignal,
): Promise<{
  items: TriageDiver[]
  total: number
  has_more: boolean
  next_offset: number | null
}> {
  const clean: Record<string, string | number> = {}
  if (params.q && params.q.trim()) clean.q = params.q.trim()
  if (params.session_id != null) clean.session_id = params.session_id
  if (params.limit != null) clean.limit = params.limit
  if (params.offset != null) clean.offset = params.offset
  const { data } = await api.get('/api/v1/clip-triage/divers', { params: clean, signal })
  return data
}

export async function createClipTriageDiver(displayName: string): Promise<TriageDiver> {
  const { data } = await api.post<TriageDiver>('/api/v1/clip-triage/divers', { display_name: displayName })
  return data
}

export async function getClipTriageCandidate(
  candidateId: number,
  signal?: AbortSignal,
): Promise<ClipCandidate> {
  const { data } = await api.get<ClipCandidate>(`/api/v1/clip-triage/candidates/${candidateId}`, { signal })
  return data
}

export async function patchClipCandidate(
  candidateId: number,
  patch: CandidatePatch,
): Promise<ClipCandidate> {
  const { data } = await api.patch<ClipCandidate>(`/api/v1/clip-triage/candidates/${candidateId}`, patch)
  if (patch.published_dive_id != null) clearLibraryCache()
  return data
}

export async function retryClipExtraction(candidateId: number): Promise<ClipCandidate> {
  const { data } = await api.post<ClipCandidate>(`/api/v1/clip-triage/candidates/${candidateId}/retry-extraction`)
  return data
}

export async function getVideoClipRuns(
  videoId: number,
  signal?: AbortSignal,
): Promise<{ session_video_id: number; runs: ClipRunInfo[] }> {
  const { data } = await api.get(`/api/v1/session-videos/${videoId}/clip-runs`, { signal })
  return data
}

const GT_NEXT_CURSOR_TAIL_RE = /"next_cursor"\s*:\s*(?:null|"([^"\\]+)")/
export const MAX_GT_EXPORT_PAGES = 500

/**
 * Download a video's Ground Truth export, following `next_cursor` continuation.
 * Each bounded server page (<= 2 MiB) is saved as its own file and released
 * before the next request, so browser memory stays at one page.
 */
export async function downloadVideoGroundTruth(videoId: number, filename: string): Promise<number> {
  const stem = `gt-${filename.replace(/\.[^.]+$/, '')}-v${videoId}`
  let cursor: string | null = null
  let page = 1
  for (;;) {
    const { data } = await api.get<Blob>(`/api/v1/session-videos/${videoId}/clip-gt/export`, {
      params: cursor ? { cursor } : undefined,
      responseType: 'blob',
    })
    const tail = await blobText(data.slice(Math.max(0, data.size - 2048)))
    const next = GT_NEXT_CURSOR_TAIL_RE.exec(tail)?.[1] ?? null
    saveBlob(data, page === 1 ? `${stem}.json` : `${stem}.part${page}.json`)
    if (!next) return page
    if (next === cursor) throw new Error('GT export cursor did not advance')
    if (page >= MAX_GT_EXPORT_PAGES) throw new Error('GT export exceeded page limit')
    cursor = next
    page += 1
  }
}

function blobText(blob: Blob): Promise<string> {
  if (typeof blob.text === 'function') return blob.text()
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result ?? ''))
    reader.onerror = () => reject(reader.error)
    reader.readAsText(blob)
  })
}

function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

export function formatClipTime(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const rem = s % 60
  return h > 0
    ? `${h}:${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`
    : `${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`
}

export type PersonalClipSuggestion = {
  id: number
  date: string | null
  preview_url: string
  token: string
  resume_after?: number
  start_s?: number
  end_s?: number
}

export type PersonalClipPage = {
  items: PersonalClipSuggestion[]
  total: number
  remaining: number
  next_after: number | null
}

export async function listPersonalClipSuggestions(
  sessionId: number | null,
  after?: number,
  signal?: AbortSignal,
): Promise<PersonalClipPage> {
  const { data } = await api.get<PersonalClipPage>('/api/v1/clip-triage/personal-suggestions', {
    params: { session_id: sessionId ?? undefined, after },
    signal,
  })
  return data
}

export async function confirmPersonalClipSuggestion(item: PersonalClipSuggestion): Promise<ClipCandidate> {
  const { data } = await api.post<ClipCandidate>(`/api/v1/clip-triage/personal-suggestions/${item.id}/confirm`, {
    token: item.token,
  })
  return data
}

export type DiverBoardAction = 'assign' | 'skip' | 'reject' | 'reset'

export type DiverBoardSession = {
  session_id: number
  date: string
  title: string | null
  pending: number
  skipped: number
}

export type DiverBoardItem = {
  id: number
  session_video_id: number
  start_s: number
  end_s: number
  /** Session clock, seconds: cards are ordered by it. */
  t: number
  /** "diver": take-off crop. "wide": no clear fall found. "none"/null: no picture (yet). */
  kind: 'diver' | 'wide' | 'none' | null
  card_url: string | null
  /** Divers the clip is named for; empty while unnamed. */
  diver_ids: number[]
  /** Unnamed and set aside ("Ignorer"): out of the pile, still listed. */
  skipped: boolean
  /** The two divers dive together; otherwise several names mean one dive each. */
  synchro: boolean
  /** Unnamed clips only: set when the three closest named cards of the session agree. */
  hint_diver_id: number | null
}

export type DiverBoard = {
  session_id: number
  unnamed: number
  total: number
  cards_ready: number
  /** False when the session holds more clips than the board loads. */
  complete: boolean
  /** Names of every diver the items refer to. */
  divers: { id: number; display_name: string }[]
  items: DiverBoardItem[]
}

export const DIVER_BOARD_APPLY_MAX = 60

export async function listDiverBoardSessions(signal?: AbortSignal): Promise<DiverBoardSession[]> {
  const { data } = await api.get<{ items: DiverBoardSession[] }>('/api/v1/clip-triage/board/sessions', { signal })
  return data.items
}

export async function getDiverBoard(sessionId: number, signal?: AbortSignal): Promise<DiverBoard> {
  const { data } = await api.get<DiverBoard>('/api/v1/clip-triage/board', {
    params: { session_id: sessionId }, signal,
  })
  return data
}

/** Applies in server-sized batches; returns the ids that were applied and how many were refused. */
export async function applyDiverBoard(
  ids: number[], action: DiverBoardAction, diverId?: number,
  more: { sync_partner_id?: number; additional_diver_ids?: number[] } = {},
): Promise<{ done: number[]; failed: number }> {
  const done: number[] = []
  let failed = 0
  for (let at = 0; at < ids.length; at += DIVER_BOARD_APPLY_MAX) {
    const { data } = await api.post<{ done: number[]; failed: { id: number; status: number }[] }>(
      '/api/v1/clip-triage/board/apply',
      { ids: ids.slice(at, at + DIVER_BOARD_APPLY_MAX), action, ...(diverId != null ? { diver_id: diverId, ...more } : {}) },
    )
    done.push(...data.done)
    failed += data.failed.length
  }
  clearLibraryCache()
  return { done, failed }
}
