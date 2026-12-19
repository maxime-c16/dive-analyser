import { api } from './api'
import { startBrowserDownload } from './clipDownloads'

export type SessionDetectionStatus = {
  status: 'idle' | 'queued' | 'running' | 'complete' | 'failed' | 'unsupported'
  count: number | null
  /** 0..1 while running (worker heartbeat). */
  progress?: number | null
  /** Estimated seconds left once the worker has started. */
  eta_seconds?: number | null
}

/** After the scans, while DiverID still looks at the session's clips. */
/** `later`: clips the worker gave up on for now and tries again a day on. */
export type SessionIdentityProgress = { done: number; total: number; eta_seconds: number | null; later?: number }

export async function getSessionIdentityProgress(sessionId: number, signal: AbortSignal): Promise<SessionIdentityProgress | null> {
  const { data } = await api.get<SessionIdentityProgress | null>(`/api/v1/shared-sessions/${sessionId}/identity-progress`, { signal })
  return data
}

export type TrainingDetectionProgress = {
  done: number
  total: number
  progress: number | null
  etaSeconds: number | null
  queued?: number
  running?: number
}

export async function getTrainingDetectionProgress(sessionId: number, signal: AbortSignal): Promise<TrainingDetectionProgress | null> {
  const { data } = await api.get<TrainingDetectionProgress | null>(`/api/v1/shared-sessions/${sessionId}/detection-progress`, { signal })
  return data
}

/** One bar for a training's recordings: scans run one after another on the Mac. */
export function aggregateDetection(statuses: SessionDetectionStatus[], durations: number[]) {
  const tracked = statuses.map((status, index) => ({ status, weight: Math.max(1, durations[index] || 1) }))
    .filter(({ status }) => status.status !== 'idle')
  const active = tracked.filter(({ status }) => status.status === 'queued' || status.status === 'running')
  if (!active.length) return null
  const totalWeight = tracked.reduce((sum, item) => sum + item.weight, 0)
  const doneWeight = tracked.reduce((sum, { status, weight }) => {
    if (status.status === 'running') return sum + weight * (status.progress ?? 0)
    return status.status === 'queued' ? sum : sum + weight
  }, 0)
  const etas = active.map(({ status }) => status.eta_seconds)
  const running = active.filter(({ status }) => status.status === 'running').length
  return {
    done: tracked.length - active.length,
    total: tracked.length,
    progress: totalWeight ? doneWeight / totalWeight : 0,
    queued: active.length - running,
    running,
    etaSeconds: running > 0 && etas.every(value => value != null) ? etas.reduce<number>((sum, value) => sum + (value ?? 0), 0) : null,
  }
}

export type SessionVideoInfo = {
  id: number
  session_id: number | null
  filename: string
  recorded_at: string | null
  recorded_date: string | null
  duration_seconds: number | null
  size_bytes: number | null
  codec_string: string | null
  audio_codec_string: string | null
  video_codec: string | null
  color_transfer: string | null
  width: number | null
  height: number | null
  fps: number | null
  bit_rate: number | null
  poster_url?: string
  animated_url?: string
  hidden?: boolean
  can_share: boolean
  detection?: SessionDetectionStatus
}

export type SharedSessionVideo = SessionVideoInfo & SharedTrainingSession & {
  guest_id: number
  guest_name: string
  video_url: string
  download_url: string
}

export const sessionVideoPaths = (id: number) => ({
  play: `/api/v1/session-videos/${id}/play`,
  download: `/api/v1/session-videos/${id}/download`,
  report: `/api/v1/session-videos/${id}/playback-issues`,
  shares: `/api/v1/session-videos/${id}/shares`,
})

export async function startSessionDetection(id: number): Promise<SessionDetectionStatus> {
  const { data } = await api.post<SessionDetectionStatus>(`/api/v1/session-videos/${id}/detection`)
  return data
}

export async function getSessionDetection(id: number, signal: AbortSignal): Promise<SessionDetectionStatus> {
  const { data } = await api.get<SessionDetectionStatus>(`/api/v1/session-videos/${id}/detection`, { signal })
  return data
}

export class SessionDownloadBusy extends Error {
  readonly retryAfterMs: number

  constructor(retryAfter: string | null) {
    super('Session download busy')
    const seconds = Number(retryAfter)
    this.retryAfterMs = (seconds > 0 && Number.isFinite(seconds) ? Math.min(seconds, 5) : 2) * 1000
  }
}

export async function startSessionDownload(id: number, signal: AbortSignal): Promise<void> {
  startBrowserDownload(await prepareSessionDownload(id, signal))
}

/** Short-lived signed attachment URL for one recording (rate-limited by the server). */
export async function prepareSessionDownload(id: number, signal: AbortSignal): Promise<string> {
  signal.throwIfAborted()
  const prepareUrl = `${sessionVideoPaths(id).download}/prepare`
  const check = new AbortController()
  const abortCheck = () => check.abort()
  signal.addEventListener('abort', abortCheck, { once: true })
  const deadline = setTimeout(abortCheck, 15_000)
  try {
    const response = await fetch(prepareUrl, { redirect: 'error', credentials: 'same-origin', signal: check.signal })
    if (!response.ok) {
      void response.body?.cancel().catch(() => {})
      if (response.status === 429) throw new SessionDownloadBusy(response.headers.get('Retry-After'))
      throw new Error('Session download unavailable')
    }
    const { url } = await response.json()
    const attachment = new URL(url)
    if (attachment.protocol !== 'https:' && attachment.protocol !== 'http:') throw new Error('Invalid attachment URL')
    check.signal.throwIfAborted()
    return attachment.href
  } finally {
    clearTimeout(deadline)
    signal.removeEventListener('abort', abortCheck)
  }
}

export async function listSessionVideos(): Promise<SessionVideoInfo[]> {
  const { data } = await api.get<{ items: SessionVideoInfo[] }>('/api/v1/session-videos')
  return data.items
}

export async function getSessionVideo(id: number): Promise<SessionVideoInfo> {
  const { data } = await api.get<SessionVideoInfo>(`/api/v1/session-videos/${id}`)
  return data
}

// StrictMode replays effects: share the in-flight exchange so one page load
// never installs two guest identities.
const pendingVisits = new Map<string, Promise<SharedSessionVideo>>()
export function visitSharedSession(shareId: string, token: string): Promise<SharedSessionVideo> {
  const key = `${shareId}#${token}`
  const existing = pendingVisits.get(key)
  if (existing) return existing
  const request = api.post<SharedSessionVideo>(`/api/v1/shared-dives/sessions/${shareId}/visit`, null, { headers: { 'X-Dive-Share': token } })
    .then(({ data }) => data)
    .finally(() => pendingVisits.delete(key))
  pendingVisits.set(key, request)
  return request
}

export function reportPlaybackIssue(url: string, reason: 'unsupported' | 'no_frames' | 'error'): void {
  api.post(url, { reason }).catch(() => { /* Counting is best-effort. */ })
}

export function formatBytes(bytes: number | null, locale: string): string {
  if (!bytes) return ''
  const fr = locale.startsWith('fr')
  const [value, unit] = bytes >= 1e9 ? [bytes / 1e9, fr ? 'Go' : 'GB'] : [bytes / 1e6, fr ? 'Mo' : 'MB']
  return `${new Intl.NumberFormat(locale, { maximumFractionDigits: value >= 10 ? 0 : 1 }).format(value)} ${unit}`
}

export function formatDuration(seconds: number | null): string {
  if (!seconds) return ''
  if (seconds < 60) return `0:${String(Math.max(1, Math.floor(seconds))).padStart(2, '0')}`
  const minutes = Math.round(seconds / 60)
  return minutes >= 60 ? `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')}` : `${minutes} min`
}

export function formatRecordingDuration(seconds: number | null): string {
  if (!seconds) return ''
  const whole = Math.floor(seconds)
  const hours = Math.floor(whole / 3600)
  const minutes = Math.floor(whole / 60) % 60
  const remainder = String(whole % 60).padStart(2, '0')
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${remainder}` : `${minutes}:${remainder}`
}

export function formatSessionDate(video: SessionVideoInfo, locale: string): string {
  const day = video.recorded_date ? new Date(`${video.recorded_date}T12:00:00`) : null
  return day ? new Intl.DateTimeFormat(locale, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }).format(day) : video.filename
}

import type { ClipTriageSessionCounts } from './clipTriageApi'

export type SharedTrainingSession = {
  detection_progress?: TrainingDetectionProgress | null
  identity_progress?: SessionIdentityProgress | null
  /** Some recording of the session, loaded or not, has scanned clips DiverID may look at. */
  identity_scanned?: boolean
  title?: string | null; can_manage?: boolean; session_id: number; date: string; videos: SessionVideoInfo[]; video_count: number;
  total_duration: number; total_bytes: number; has_more: boolean; next_video_id?: number | null;
  clip_triage?: ClipTriageSessionCounts | null
}
export async function getTrainingSession(id: number): Promise<SharedTrainingSession> {
  return (await api.get(`/api/v1/shared-sessions/${id}`)).data
}
export async function trainingSessions(before?: number): Promise<{items: SharedTrainingSession[]; next_cursor: number | null}> {
  return (await api.get('/api/v1/shared-sessions', {params: {before}})).data
}
