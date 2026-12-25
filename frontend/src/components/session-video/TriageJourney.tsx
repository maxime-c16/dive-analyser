import { useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import { Check, Clock3, Delete, MoreHorizontal, PencilLine, X } from 'lucide-react'
import type { ClipApparatus, ClipModifier } from '../../services/clipTriageApi'

/**
 * Mobile review details as one compact step bar under (or over) the video:
 * each step replaces the previous one in the same space (#269).
 *
 * Size follows use: the likely answer and Publish are the biggest targets,
 * rare details (modifiers, note, later, reject) sit behind the "⋯" menu.
 */
export type JourneyCard = 'code' | 'apparatus' | 'rating'
export const JOURNEY_CARDS: readonly JourneyCard[] = ['code', 'apparatus', 'rating']

type Apparatus = { platform_type: ClipApparatus; height: string }

const DIGITS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'] as const
const POSITIONS = ['A', 'B', 'C', 'D'] as const
const LETTERS = ['F', 'B', 'M', 'G', 'P'] as const
const APPARATUS: { type: ClipApparatus; height: string }[] = [
  { type: 'springboard', height: '1m' }, { type: 'springboard', height: '3m' },
  { type: 'platform', height: '1m' }, { type: 'platform', height: '3m' }, { type: 'platform', height: '5m' },
  { type: 'platform', height: '7.5m' }, { type: 'platform', height: '10m' },
]

export type TriageJourneyProps = {
  card: JourneyCard
  disabled?: boolean
  recap: { card: JourneyCard; label: string }[]
  onCard: (card: JourneyCard) => void
  code: string
  codeError: boolean
  codeChoices: { code: string; suggested: boolean }[]
  onCode: (code: string) => void
  apparatus: Apparatus | null
  suggestedApparatus: Apparatus | null
  onApparatus: (value: Apparatus) => void
  rating: {
    title: string
    selected: string | null
    complete: boolean
    onLetter: (letter: string) => void
    /** Phase 1 / phase 2 (or each synchro diver): tap one to rate or change it. */
    slots?: { slot: 1 | 2; label: string; value: string | null; active: boolean; disabled: boolean; onSelect: () => void }[]
  }
  visibility: { value: 'public' | 'private'; onToggle: () => void } | null
  modifiers: { all: readonly ClipModifier[]; selected: readonly ClipModifier[]; onToggle: (code: ClipModifier) => void }
  note: { value: string; onChange: (value: string) => void; onDone: () => void }
  onPublish: () => void
  onLater: () => void
  onReject: () => void
  hideReject?: boolean
  secondaryAction?: { label: string; onAction: () => void }
}

/** Closes a step-bar menu when the user taps anywhere else. */
export function useCloseOutside(ref: RefObject<HTMLElement | null>, open: boolean, close: () => void) {
  const closeRef = useRef(close)
  closeRef.current = close
  useEffect(() => {
    if (!open) return
    const onPointer = (event: PointerEvent) => {
      if (!ref.current?.contains(event.target as Node)) closeRef.current()
    }
    document.addEventListener('pointerdown', onPointer, true)
    return () => document.removeEventListener('pointerdown', onPointer, true)
  }, [ref, open])
}

export function TriageJourney(props: TriageJourneyProps) {
  const { t } = useTranslation()
  const [menuOpen, setMenuOpen] = useState(false)
  const [noteOpen, setNoteOpen] = useState(false)
  const barRef = useRef<HTMLFieldSetElement>(null)
  useCloseOutside(barRef, menuOpen, () => setMenuOpen(false))

  const fromMenu = (action: () => void) => () => {
    setMenuOpen(false)
    action()
  }

  return (
    <fieldset ref={barRef} className="triage-stepbar" data-card={props.card} disabled={props.disabled} aria-label={t('clipTriage.journey.title')}>
      {menuOpen && (
        <div className="triage-stepbar-menu" role="menu">
          <div className="triage-stepbar-menu-mods" role="group" aria-label={t('clipTriage.journey.modifiersQuestion')}>
            {props.modifiers.all.map((code) => (
              <button
                key={code}
                type="button"
                role="menuitemcheckbox"
                aria-checked={props.modifiers.selected.includes(code)}
                aria-pressed={props.modifiers.selected.includes(code)}
                title={t(`dives.modifierNames.${code}`)}
                onClick={() => props.modifiers.onToggle(code)}
              >
                <strong>{code}</strong>
                <small>{t(`dives.modifierNames.${code}`)}</small>
              </button>
            ))}
          </div>
          <button type="button" role="menuitem" onClick={fromMenu(() => setNoteOpen(true))}>
            <PencilLine size={16} aria-hidden />
            <span className="truncate">{props.note.value || t('clipTriage.journey.addNote')}</span>
          </button>
          <button type="button" role="menuitem" onClick={fromMenu(props.onLater)}>
            <Clock3 size={16} aria-hidden />
            {t('clipTriage.journey.later')}
          </button>
          {props.secondaryAction && (
            <button type="button" role="menuitem" onClick={fromMenu(props.secondaryAction.onAction)}>
              <X size={16} aria-hidden />
              {props.secondaryAction.label}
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
      {noteOpen ? (
        <div className="triage-stepbar-row">
          <input
            autoFocus
            className="triage-stepbar-input"
            maxLength={2000}
            placeholder={t('clipTriage.notePlaceholder')}
            aria-label={t('deposits.note')}
            value={props.note.value}
            onChange={(event) => props.note.onChange(event.target.value)}
            onKeyDown={(event) => { if (event.key === 'Enter') event.currentTarget.blur() }}
            onBlur={() => { props.note.onDone(); setNoteOpen(false) }}
          />
          <button type="button" className="triage-stepbar-btn" data-variant="quiet" data-size="sm">OK</button>
        </div>
      ) : (
        <Step {...props} menuOpen={menuOpen} onMenu={() => setMenuOpen((open) => !open)} />
      )}
    </fieldset>
  )
}

function Head({ props, title, menuOpen, onMenu, children }: {
  props: TriageJourneyProps
  title: ReactNode
  menuOpen: boolean
  onMenu: () => void
  children?: ReactNode
}) {
  const { t } = useTranslation()
  const extras = [...props.modifiers.selected, ...(props.note.value.trim() ? ['✎'] : [])]
  return (
    <div className="triage-stepbar-head">
      {/* Scrolls rather than hiding a chip under ⋯ on narrow phones. */}
      <div className="triage-stepbar-recap" data-scroll>
        {props.recap.map(({ card, label }) => (
          <button key={card} type="button" className="triage-stepbar-pill" onClick={() => props.onCard(card)}>{label}</button>
        ))}
        {extras.length > 0 && (
          <button type="button" className="triage-stepbar-pill" data-tone="extra" onClick={onMenu}>{extras.join(' ')}</button>
        )}
        {title && <span className="triage-stepbar-title">{title}</span>}
        {children}
      </div>
      <div className="triage-stepbar-actions">
        {props.visibility && (
          <button type="button" onClick={props.visibility.onToggle}>
            {t(props.visibility.value === 'public' ? 'clipTriage.visibilityPublic' : 'clipTriage.visibilityPrivate')}
          </button>
        )}
        <button
          type="button"
          data-icon
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          aria-label={t('clipTriage.journey.more')}
          title={t('clipTriage.journey.more')}
          onClick={onMenu}
        >
          <MoreHorizontal size={18} aria-hidden />
        </button>
      </div>
    </div>
  )
}

function Step(props: TriageJourneyProps & { menuOpen: boolean; onMenu: () => void }) {
  const { t } = useTranslation()
  const [typing, setTyping] = useState(false)
  const [digitsOverride, setDigitsOverride] = useState(false)
  const head = (title: ReactNode, children?: ReactNode) => (
    <Head props={props} title={title} menuOpen={props.menuOpen} onMenu={props.onMenu}>{children}</Head>
  )

  if (props.card === 'code') {
    const keypad = typing || props.code !== '' || props.codeChoices.length === 0
    const digits = props.code.replace(/\D/g, '').length
    const lettersDue = digits >= 4 || (digits >= 3 && props.code[0] !== '5')
    const page = lettersDue && !digitsOverride ? 'letters' : 'digits'
    // The likeliest code is the biggest target: the suggestion, else the last one used.
    const likely = props.codeChoices.find((choice) => choice.suggested)?.code ?? props.codeChoices[0]?.code
    const type = (key: string) => {
      setDigitsOverride(false)
      props.onCode((props.code + key).slice(0, 5))
    }
    const erase = () => {
      setDigitsOverride(false)
      if (!props.code) setTyping(false)
      props.onCode(props.code.slice(0, -1))
    }
    return (
      <>
        {head(t('clipTriage.journey.step.code'), keypad && (
          <output className="triage-stepbar-code" data-error={props.codeError || undefined}>
            {props.code}<span className="triage-stepbar-caret" aria-hidden />
          </output>
        ))}
        <div className="triage-stepbar-row">
          {!keypad ? (
            <>
              {props.codeChoices.map(({ code }) => (
                <button
                  key={code}
                  type="button"
                  className="triage-stepbar-btn font-mono"
                  data-size={code === likely ? 'lg' : undefined}
                  data-highlighted={code === likely || undefined}
                  onClick={() => props.onCode(code)}
                >
                  {code}
                </button>
              ))}
              <button type="button" className="triage-stepbar-btn" data-variant="quiet" data-size="sm" onClick={() => setTyping(true)}>
                {t('clipTriage.journey.typeCode')}
              </button>
            </>
          ) : (
            <>
              {page === 'digits'
                ? DIGITS.map((key) => (
                  <button key={key} type="button" className="triage-stepbar-key" disabled={digits >= 4} onClick={() => type(key)}>{key}</button>
                ))
                : (
                  <>
                    {POSITIONS.map((key) => (
                      <button key={key} type="button" className="triage-stepbar-btn" data-variant="accent" onClick={() => type(key)}>{key}</button>
                    ))}
                    {digits < 4 && (
                      <button type="button" className="triage-stepbar-key" data-wide onClick={() => setDigitsOverride(true)}>123</button>
                    )}
                  </>
                )}
              <button type="button" className="triage-stepbar-key" data-erase aria-label={t('clipTriage.journey.erase')} onClick={erase}>
                <Delete size={18} aria-hidden />
              </button>
            </>
          )}
        </div>
      </>
    )
  }

  if (props.card === 'apparatus') {
    const same = (a: Apparatus | null, item: { type: ClipApparatus; height: string }) => a?.platform_type === item.type && a.height === item.height
    return (
      <>
        {head(t('clipTriage.journey.step.apparatus'))}
        <div className="triage-stepbar-row">
          {APPARATUS.map((item) => {
            const likely = same(props.suggestedApparatus, item)
            return (
              <button
                key={`${item.type}:${item.height}`}
                type="button"
                className="triage-stepbar-btn"
                data-kind={item.type}
                data-size={likely ? 'lg' : undefined}
                aria-pressed={same(props.apparatus, item)}
                data-highlighted={likely || undefined}
                onClick={() => props.onApparatus({ platform_type: item.type, height: item.height })}
              >
                <strong>{item.height.replace('m', '')}</strong>
                <small>{t(`clipTriage.journey.short.${item.type}`)}</small>
              </button>
            )
          })}
        </div>
      </>
    )
  }

  return (
    <>
      {props.rating.slots
        ? head(null, props.rating.slots.map((slot) => (
          <button
            key={slot.slot}
            type="button"
            className="triage-stepbar-pill"
            data-tone="slot"
            aria-label={slot.value ? `${slot.label} ${slot.value}` : slot.label}
            aria-pressed={slot.active}
            disabled={slot.disabled}
            onClick={slot.onSelect}
          >
            <span className="truncate">{slot.label}</span>
            <strong>{slot.value ?? (slot.slot === 2 ? '+' : '–')}</strong>
          </button>
        )))
        : head(props.rating.title)}
      <div className="triage-stepbar-row">
        {LETTERS.map((letter) => (
          <button
            key={letter}
            type="button"
            className={`triage-stepbar-btn triage-letter is-${letter}`}
            aria-pressed={props.rating.selected === letter}
            onClick={() => props.rating.onLetter(letter)}
          >
            {letter}
          </button>
        ))}
        {/* Always in place, so the letters never move when it turns on. */}
        <button
          type="button"
          className="triage-stepbar-btn"
          data-variant="primary"
          data-size="xl"
          disabled={!props.rating.complete}
          onClick={props.onPublish}
        >
          <Check size={18} aria-hidden />
          {t('clipTriage.journey.publish')}
        </button>
      </div>
    </>
  )
}
