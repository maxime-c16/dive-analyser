import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Check, MoreHorizontal, Search, SkipForward, X } from 'lucide-react'
import type { TriageDiver } from '../../services/clipTriageApi'
import { useCloseOutside } from './TriageJourney'
import { TriageDiverSearch } from './TriageDiverSearch'

/**
 * Mobile diver assignment as one step bar over the video (#269).
 *
 * Size follows use: most clips are skipped, so Skip is the biggest target;
 * the likely diver comes next. Less likely divers are small pills, and
 * group modes, search and reject sit behind the "⋯" menu.
 */
export type AssignMode = 'solo' | 'multiple' | 'synchro'
const MODES: readonly AssignMode[] = ['solo', 'multiple', 'synchro']
const ROW_DIVERS = 3
const HEAD_DIVERS = 3

export type TriageAssignBarProps = {
  disabled?: boolean
  divers: TriageDiver[]
  likelyId: number | null
  selectedIds: readonly number[]
  maxSelected: number
  onDiver: (diver: TriageDiver) => void
  mode: AssignMode
  onMode: (mode: AssignMode) => void
  /** Shown when a tap only selects (group modes, express off). */
  confirm: { label: string; disabled: boolean; onConfirm: () => void } | null
  /** Search scope and whether a new diver may be added from it. */
  sessionId: number | null
  canCreate: boolean
  onSkip: () => void
  onReject: () => void
  hideReject?: boolean
  hideModes?: boolean
  hideSearch?: boolean
  skipLabel?: string
  primaryLabel?: string
}

export function TriageAssignBar(props: TriageAssignBarProps) {
  const { t } = useTranslation()
  const [menuOpen, setMenuOpen] = useState(false)
  const [searching, setSearching] = useState(false)
  const barRef = useRef<HTMLFieldSetElement>(null)
  useCloseOutside(barRef, menuOpen, () => setMenuOpen(false))

  const fromMenu = (action: () => void) => () => {
    setMenuOpen(false)
    action()
  }
  const chip = (diver: TriageDiver) => {
    const selected = props.selectedIds.includes(diver.id)
    return {
      'aria-pressed': selected,
      'data-highlighted': diver.id === props.likelyId || undefined,
      disabled: !selected && props.selectedIds.length >= props.maxSelected,
      onClick: () => props.onDiver(diver),
    }
  }
  const rowDivers = props.divers.slice(0, ROW_DIVERS)
  // The confirm pill needs the room in group modes; search covers the rest.
  const headDivers = props.divers.slice(ROW_DIVERS, ROW_DIVERS + (props.confirm ? 1 : HEAD_DIVERS))
  const hasMenu = !props.hideModes || !props.hideSearch || !props.hideReject

  if (searching) {
    return (
      <TriageDiverSearch
        disabled={props.disabled}
        ranked={props.divers}
        selectedIds={props.selectedIds}
        sessionId={props.sessionId}
        canCreate={props.canCreate}
        onPick={(diver) => {
          setSearching(false)
          props.onDiver(diver)
        }}
        onClose={() => setSearching(false)}
      />
    )
  }

  return (
    <fieldset ref={barRef} className="triage-stepbar" data-card="assign" data-mode={props.mode} disabled={props.disabled} aria-label={t('clipTriage.diver')}>
      {menuOpen && hasMenu && (
        <div className="triage-stepbar-menu" role="menu">
          {!props.hideModes && (
            <div className="triage-stepbar-menu-mods" role="group" aria-label={t('clipTriage.assignmentMode')}>
              {MODES.map((mode) => (
                <button key={mode} type="button" role="menuitemradio" aria-checked={props.mode === mode} aria-pressed={props.mode === mode} onClick={() => props.onMode(mode)}>
                  <strong>{t(`clipTriage.journey.mode.${mode}`)}</strong>
                </button>
              ))}
            </div>
          )}
          {!props.hideSearch && (
            <button type="button" role="menuitem" onClick={fromMenu(() => setSearching(true))}>
              <Search size={16} aria-hidden />
              {t('clipTriage.journey.otherDiver')}
            </button>
          )}
          {!props.hideReject && (
            <button type="button" role="menuitem" data-tone="danger" onClick={fromMenu(props.onReject)}>
              <X size={16} aria-hidden />
              {t('clipTriage.reject')}
            </button>
          )}
        </div>
      )}
      {(props.mode !== 'solo' || headDivers.length > 0 || !props.hideSearch || props.confirm || hasMenu) && (
        <div className="triage-stepbar-head">
          <div className="triage-stepbar-recap">
            {/* Solo needs no title: the names say it, and they get the room. */}
            {props.mode !== 'solo' && <span className="triage-stepbar-title">{t(`clipTriage.journey.mode.${props.mode}`)}</span>}
            {headDivers.map((diver) => (
              <button key={diver.id} type="button" className="triage-stepbar-pill" data-tone="diver" {...chip(diver)}>
                <span className="truncate">{diver.display_name}</span>
              </button>
            ))}
            {!props.hideSearch && (
              <button type="button" className="triage-stepbar-pill" data-tone="diver" aria-label={t('clipTriage.journey.otherDiver')} onClick={() => setSearching(true)}>
                <Search size={14} aria-hidden />
              </button>
            )}
          </div>
          <div className="triage-stepbar-actions">
            {props.confirm && (
              <button type="button" data-variant="primary" disabled={props.confirm.disabled} onClick={props.confirm.onConfirm}>
                <Check size={14} aria-hidden />
                {props.confirm.label}
              </button>
            )}
            {hasMenu && (
              <button
                type="button"
                data-icon
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                aria-label={t('clipTriage.journey.more')}
                title={t('clipTriage.journey.more')}
                onClick={() => setMenuOpen((open) => !open)}
              >
                <MoreHorizontal size={18} aria-hidden />
              </button>
            )}
          </div>
        </div>
      )}
      <div className="triage-stepbar-row">
        {rowDivers.map((diver, index) => (
          <button
            key={diver.id}
            type="button"
            className="triage-stepbar-btn"
            data-kind={props.primaryLabel ? undefined : 'diver'}
            data-variant={props.primaryLabel ? 'primary' : undefined}
            data-size={props.primaryLabel ? 'xl' : index === 0 ? 'lg' : undefined}
            {...chip(diver)}
          >
            {props.primaryLabel && <Check size={18} aria-hidden />}
            <span className="truncate">{props.primaryLabel ?? diver.display_name}</span>
          </button>
        ))}
        <button type="button" className="triage-stepbar-btn" data-variant="skip" data-size="xl" onClick={props.onSkip}>
          {!props.skipLabel && <SkipForward size={18} aria-hidden />}
          {props.skipLabel ?? t('clipTriage.skip')}
        </button>
      </div>
    </fieldset>
  )
}
