import { CheckCircle2, Gem, Mountain, Sparkles, type LucideIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { DiveMoment } from '../utils/attemptPresentation'
import './momentBadge.css'

const ICONS: Record<DiveMoment['kind'], LucideIcon> = {
  first_perfect: Gem,
  first_height: Mountain,
  first_success: CheckCircle2,
  first_dive: Sparkles,
}

/** Milestones are rare and get the bright sticker; "first dive" mostly means
 * the first time it was recorded, so it stays quiet. */
export const isMilestone = (kind: DiveMoment['kind']) => kind !== 'first_dive'

export function useMomentText() {
  const { t } = useTranslation()
  return (moment: Pick<DiveMoment, 'kind' | 'dive_code' | 'height'>) => t(`clipViewer.moment.${moment.kind}`, {
    code: moment.dive_code, height: moment.height.replace(/^(\d+(?:\.\d+)?)m$/i, '$1 m'),
  })
}

/** A diver's first, as a sticker: on the video (`overlay`) or on a page. */
export default function MomentBadge({ moment, overlay = false }: {
  moment: Pick<DiveMoment, 'kind' | 'dive_code' | 'height'>
  overlay?: boolean
}) {
  const text = useMomentText()
  const Icon = ICONS[moment.kind] ?? Sparkles
  const tone = isMilestone(moment.kind) ? 'is-milestone' : 'is-quiet'
  return <span className={`moment-badge ${tone}${overlay ? ' is-overlay' : ''}`} data-kind={moment.kind}>
    <span className="moment-badge-icon" aria-hidden="true"><Icon size={13} strokeWidth={2.5} /></span>
    <span className="moment-badge-text">{text(moment)}</span>
  </span>
}
