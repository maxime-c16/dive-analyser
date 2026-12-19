import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatRemaining } from '../services/transfers'

type Props = {
  /** 0..1; null shows an indeterminate bar (work started, size unknown). */
  value: number | null
  /** What is progressing, also the bar's accessible name. */
  label: string
  /** Stable label for the live region if the visible text contains byte counts. */
  announcementLabel?: string
  /** Seconds left, shown as "≈ 4 min left" when known. */
  etaSeconds?: number | null
  etaKind?: 'remaining' | 'review' | 'scan'
  /** Monotonic expiry for estimates that depend on live progress reports. */
  etaValidUntil?: number | null
  staleStatus?: string
  /** Also say at what time of day it ends. */
  showEnd?: boolean
  status?: string
  className?: string
}

/** One progress bar for every long task (downloads, detection): value, label, time left. */
export default function ProgressMeter({
  value, label, announcementLabel = label, etaSeconds, etaKind = 'remaining', etaValidUntil, staleStatus, showEnd = false, status, className = '',
}: Props) {
  const { t, i18n } = useTranslation()
  const [expiredAt, setExpiredAt] = useState<number | null>(null)
  useEffect(() => {
    if (etaValidUntil == null) return
    const timer = setTimeout(() => setExpiredAt(etaValidUntil), Math.max(0, etaValidUntil - performance.now()))
    return () => clearTimeout(timer)
  }, [etaValidUntil])
  const pct = value == null ? null : Math.round(Math.min(1, Math.max(0, value)) * 100)
  const stale = etaValidUntil != null && etaValidUntil === expiredAt
  const remaining = formatRemaining(stale ? null : etaSeconds, i18n.language)
  const [end, setEnd] = useState<string | null>(null)
  useEffect(() => {
    setEnd(showEnd && etaSeconds ? new Intl.DateTimeFormat(i18n.language, { hour: 'numeric', minute: '2-digit' })
      .format(Date.now() + etaSeconds * 1000) : null)
  }, [etaSeconds, i18n.language, showEnd])
  const left = remaining && t(`progress.${etaKind}`, { time: remaining })
  const timing = left ? (end ? `${left} · ${t('progress.endsAt', { time: end })}` : left) : stale ? staleStatus ?? t('progress.waitingForBytes') : status
  const percent = pct == null ? null : new Intl.NumberFormat(i18n.language, { style: 'percent' }).format(pct / 100)
  // Screen readers hear the label and 10 % steps, not every chunk.
  const step = pct == null ? null : new Intl.NumberFormat(i18n.language, { style: 'percent' }).format(Math.floor(pct / 10) / 10)
  const spoken = [percent, timing].filter(Boolean).join(' · ')
  return (
    <div className={`progress-meter ${className}`}>
      <span className="sr-only" role="status">{[announcementLabel, step, stale && timing].filter(Boolean).join(' · ')}</span>
      <div className="progress-meter-text" aria-hidden="true">
        <span>{label}</span>
        <span className="progress-meter-eta">
          {percent}
          {pct != null && timing && ' · '}
          {timing}
        </span>
      </div>
      <div
        className="progress-meter-track"
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct ?? undefined}
        aria-valuetext={spoken || undefined}
      >
        <div
          className={`progress-meter-fill${pct == null ? ' progress-meter-indeterminate' : ''}`}
          style={pct == null ? undefined : { width: `${pct}%` }}
        />
      </div>
    </div>
  )
}
