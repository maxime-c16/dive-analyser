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
  className?: string
}

/** One progress bar for every long task (downloads, detection): value, label, time left. */
export default function ProgressMeter({ value, label, announcementLabel = label, etaSeconds, className = '' }: Props) {
  const { t, i18n } = useTranslation()
  const pct = value == null ? null : Math.round(Math.min(1, Math.max(0, value)) * 100)
  const remaining = formatRemaining(etaSeconds, i18n.language)
  const percent = pct == null ? null : new Intl.NumberFormat(i18n.language, { style: 'percent' }).format(pct / 100)
  // Screen readers hear the label and 10 % steps, not every chunk.
  const step = pct == null ? null : new Intl.NumberFormat(i18n.language, { style: 'percent' }).format(Math.floor(pct / 10) / 10)
  const spoken = [percent, remaining && t('progress.remaining', { time: remaining })].filter(Boolean).join(' · ')
  return (
    <div className={`progress-meter ${className}`}>
      <span className="sr-only" role="status">{step ? `${announcementLabel} · ${step}` : announcementLabel}</span>
      <div className="progress-meter-text" aria-hidden="true">
        <span>{label}</span>
        <span className="progress-meter-eta">
          {percent}
          {pct != null && remaining && ' · '}
          {remaining && t('progress.remaining', { time: remaining })}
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
