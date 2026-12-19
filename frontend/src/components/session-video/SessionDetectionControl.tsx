import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import ProgressMeter from '../ProgressMeter'
import { getSessionDetection, startSessionDetection, type SessionDetectionStatus } from '../../services/sessionVideosApi'

type Props = {
  videoId: number
  sessionId: number
  initial: SessionDetectionStatus
  /** Lets the gallery sum every recording into one training-level bar. */
  onChange?: (videoId: number, status: SessionDetectionStatus) => void
}

const actionStyle = 'touch-target rounded border border-app bg-app-panel-elevated px-3 text-sm font-semibold text-app-text'
// Running scans report progress every ~20 s; queued ones change rarely.
const POLL_RUNNING_MS = 8000
const POLL_QUEUED_MS = 15000
const POLL_IDENTITY_MS = 15000

export default function SessionDetectionControl({ videoId, sessionId, initial, onChange }: Props) {
  const { t } = useTranslation()
  const [detection, setDetection] = useState(initial)
  const [starting, setStarting] = useState(false)
  const [startError, setStartError] = useState(false)
  const identity = detection.status === 'complete' ? detection.identity : undefined
  const active = detection.status === 'queued' || detection.status === 'running' || Boolean(identity)
  const etaValidUntil = useMemo(() => detection.eta_seconds ? performance.now() + 30_000 : null, [detection])
  const identityValidUntil = useMemo(() => detection.identity ? performance.now() + 60_000 : null, [detection])

  useEffect(() => { onChange?.(videoId, detection) }, [detection, onChange, videoId])

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const delay = detection.status === 'running' ? POLL_RUNNING_MS : detection.status === 'complete' ? POLL_IDENTITY_MS : POLL_QUEUED_MS

    async function refresh() {
      try {
        const state = await getSessionDetection(videoId, controller.signal)
        if (!controller.signal.aborted) setDetection(state)
      } catch {
        // Retry on the next poll if the app is reconnecting.
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, delay)
    }

    timer = setTimeout(refresh, delay)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [active, detection.status, videoId])

  async function start() {
    setStarting(true)
    setStartError(false)
    try {
      setDetection(await startSessionDetection(videoId))
    } catch {
      setStartError(true)
    } finally {
      setStarting(false)
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm text-app-muted">
      {identity && (
        <ProgressMeter
          value={identity.total ? identity.done / identity.total : null}
          label={t('sessionVideo.identityProgress', { done: identity.done, total: identity.total })}
          announcementLabel={t('sessionVideo.identityLabel')}
          etaSeconds={identity.eta_seconds}
          etaValidUntil={identityValidUntil}
          staleStatus={t('sessionVideo.detectionAwaitingUpdate')}
          showEnd
        />
      )}
      {(starting || (active && !identity)) && (
        <ProgressMeter
          value={detection.status === 'running' ? detection.progress ?? null : 0}
          label={t(detection.status === 'running' ? 'sessionVideo.detectionProgress' : 'sessionVideo.detectionQueued')}
          etaSeconds={detection.status === 'running' ? detection.eta_seconds : null}
          etaValidUntil={detection.status === 'running' ? etaValidUntil : null}
          staleStatus={t('sessionVideo.detectionAwaitingUpdate')}
          status={detection.status === 'running' ? t('progress.estimating') : t('sessionVideo.detectionWaiting')}
        />
      )}
      {detection.status === 'unsupported' && <span role="status">{t('sessionVideo.detectionUnsupported')}</span>}
      {detection.status === 'complete' && (
        detection.count
          ? <Link className={actionStyle} to={`/triage?session=${sessionId}`}>{t('sessionVideo.detectionReview', { count: detection.count })}</Link>
          : <span role="status">{t('sessionVideo.detectionEmpty')}</span>
      )}
      {detection.status === 'failed' && <span role="status">{t('sessionVideo.detectionFailed')}</span>}
      {(detection.status === 'idle' || detection.status === 'failed' || detection.status === 'unsupported') && !starting && (
        <button className={actionStyle} type="button" onClick={() => void start()}>
          {t(detection.status === 'idle' ? 'sessionVideo.detectDives' : 'sessionVideo.detectionRetry')}
        </button>
      )}
      {startError && <span role="alert">{t('sessionVideo.detectionStartError')}</span>}
    </div>
  )
}
