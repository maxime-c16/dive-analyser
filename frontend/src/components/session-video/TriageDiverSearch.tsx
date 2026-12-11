import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronLeft, Keyboard, Plus, X } from 'lucide-react'
import { createClipTriageDiver, listClipTriageDivers, type TriageDiver } from '../../services/clipTriageApi'
import { rankDivers, searchText } from './diverTypeAhead'

/**
 * Find any diver without leaving the step bar: initials are grouped like a
 * phone keypad, so two taps reach a name and the video stays in view. Typing
 * stays one key away, for a new diver or a rare spelling.
 */
const GROUPS = ['ABC', 'DEF', 'GHI', 'JKL', 'MNO', 'PQR', 'STU', 'VWXYZ'] as const
const GROUP_LABEL: Record<string, string> = { VWXYZ: 'V–Z' }
const PAGE = 100
const MAX_PAGES = 5

type Directory = { items: TriageDiver[]; complete: boolean }
const directoryCache = new Map<string, Promise<Directory>>()

function loadDirectory(sessionId: number | null): Promise<Directory> {
  const key = String(sessionId ?? 'all')
  let pending = directoryCache.get(key)
  if (!pending) {
    pending = (async () => {
      const items: TriageDiver[] = []
      let offset: number | null = 0
      for (let page = 0; page < MAX_PAGES && offset != null; page += 1) {
        const response = await listClipTriageDivers({ session_id: sessionId, limit: PAGE, offset })
        items.push(...response.items)
        offset = response.has_more ? response.next_offset : null
      }
      return { items, complete: offset == null }
    })()
    pending.catch(() => directoryCache.delete(key))
    directoryCache.set(key, pending)
  }
  return pending
}

function initial(diver: TriageDiver) {
  return searchText(diver.display_name).charAt(0).toUpperCase()
}

function groupOf(letter: string) {
  const index = GROUPS.findIndex((group) => group.includes(letter))
  return index < 0 ? GROUPS.length - 1 : index
}

export function TriageDiverSearch({
  disabled, ranked, selectedIds, excludeId, sessionId, canCreate, showRecent, targets, onPick, onClose,
}: {
  disabled?: boolean
  /** Likely and recent divers, best first: they lead every result list. */
  ranked: TriageDiver[]
  selectedIds: readonly number[]
  /** A diver that cannot be picked here (the other half of a synchro pair). */
  excludeId?: number | null
  sessionId: number | null
  canCreate: boolean
  /** Offer the first recent divers as one-tap pills above the keypad. */
  showRecent?: boolean
  /** Which diver of a synchro pair is being changed. */
  targets?: { label: string; active: boolean; onSelect: () => void }[]
  onPick: (diver: TriageDiver) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [directory, setDirectory] = useState<Directory | null>(null)
  const [failed, setFailed] = useState(false)
  const [group, setGroup] = useState<number | null>(null)
  const [letter, setLetter] = useState<string | null>(null)
  const [typing, setTyping] = useState(false)
  const [query, setQuery] = useState('')
  const [remote, setRemote] = useState<{ query: string; items: TriageDiver[] } | null>(null)
  const [creating, setCreating] = useState(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    loadDirectory(sessionId)
      .then((value) => { if (mounted.current) setDirectory(value) })
      .catch(() => { if (mounted.current) setFailed(true) })
  }, [sessionId])

  const everyone = useMemo(() => {
    const rank = new Map(ranked.map((diver, index) => [diver.id, index]))
    const all = Array.from(new Map([...ranked, ...(directory?.items ?? [])].map((diver) => [diver.id, diver])).values())
      .filter((diver) => diver.id !== excludeId)
    return all.sort((a, b) => (rank.get(a.id) ?? 1e6) - (rank.get(b.id) ?? 1e6)
      || a.display_name.localeCompare(b.display_name, undefined, { sensitivity: 'base' }))
  }, [ranked, directory, excludeId])

  const counts = useMemo(() => {
    const byGroup = GROUPS.map(() => 0)
    for (const diver of everyone) byGroup[groupOf(initial(diver))] += 1
    return byGroup
  }, [everyone])

  // A partial directory falls back to the server for typed searches.
  const trimmed = query.trim()
  useEffect(() => {
    if (!typing || !trimmed || directory?.complete) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void listClipTriageDivers({ q: trimmed, session_id: sessionId, limit: 12 }, controller.signal)
        .then(({ items }) => { if (!controller.signal.aborted) setRemote({ query: trimmed, items }) })
        .catch(() => undefined)
    }, 150)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [typing, trimmed, directory, sessionId])

  const pick = (diver: TriageDiver) => { if (!disabled) onPick(diver) }
  const create = async () => {
    setCreating(true)
    try {
      const diver = await createClipTriageDiver(trimmed)
      if (mounted.current) pick(diver)
    } catch {
      if (mounted.current) setFailed(true)
    } finally {
      if (mounted.current) setCreating(false)
    }
  }
  const nameButton = (diver: TriageDiver) => (
    <button
      key={diver.id}
      type="button"
      className="triage-stepbar-btn"
      data-kind="diver"
      aria-pressed={selectedIds.includes(diver.id)}
      onClick={() => pick(diver)}
    >
      <span className="truncate">{diver.display_name}</span>
    </button>
  )
  const close = (
    <div className="triage-stepbar-actions">
      <button type="button" data-icon aria-label={t('common.close')} title={t('common.close')} onClick={onClose}>
        <X size={17} aria-hidden />
      </button>
    </div>
  )

  let head: ReactNode
  let row: ReactNode
  if (typing) {
    const words = searchText(trimmed).split(' ').filter(Boolean)
    const literal = everyone.filter((diver) => words.every((word) => searchText(diver.display_name).includes(word)))
    const matches = trimmed
      ? Array.from(new Map([...literal, ...rankDivers(trimmed, everyone, 8), ...(remote?.query === trimmed ? remote.items.filter((diver) => diver.id !== excludeId) : [])]
        .map((diver) => [diver.id, diver])).values()).slice(0, 8)
      : []
    const exact = matches.some((diver) => searchText(diver.display_name) === searchText(trimmed))
    head = (
      <div className="triage-stepbar-head">
        <div className="triage-stepbar-recap" data-scroll>
          {!trimmed && <span className="triage-stepbar-title">{t('clipTriage.journey.typeName')}</span>}
          {trimmed && !matches.length && !canCreate && <span className="triage-stepbar-title">{t('clipTriage.noDiverMatch')}</span>}
          {matches.map((diver) => (
            <button
              key={diver.id}
              type="button"
              className="triage-stepbar-pill"
              data-tone="diver"
              aria-pressed={selectedIds.includes(diver.id)}
              // Keep the keyboard open until the pick lands.
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => pick(diver)}
            >
              <span className="truncate">{diver.display_name}</span>
            </button>
          ))}
          {canCreate && trimmed && !exact && (
            <button type="button" className="triage-stepbar-pill" data-tone="create" disabled={creating}
              onPointerDown={(event) => event.preventDefault()} onClick={() => void create()}>
              <Plus size={13} aria-hidden />
              <span className="truncate">{trimmed}</span>
            </button>
          )}
        </div>
        {close}
      </div>
    )
    row = (
      <div className="triage-stepbar-row">
        <button type="button" className="triage-stepbar-key" data-erase aria-label={t('common.back')} onClick={() => { setTyping(false); setQuery('') }}>
          <ChevronLeft size={20} aria-hidden />
        </button>
        <input
          autoFocus
          className="triage-stepbar-input"
          enterKeyHint="go"
          autoCapitalize="words"
          autoComplete="off"
          autoCorrect="off"
          spellCheck={false}
          maxLength={100}
          placeholder={t('clipTriage.searchDiver')}
          aria-label={t('clipTriage.searchDiver')}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== 'Enter') return
            const first = everyone.find((diver) => words.every((word) => searchText(diver.display_name).includes(word)))
            if (first) pick(first)
          }}
        />
      </div>
    )
  } else if (group == null) {
    head = (
      <div className="triage-stepbar-head">
        <div className="triage-stepbar-recap" data-scroll>
          {targets?.map((target) => (
            <button key={target.label} type="button" className="triage-stepbar-pill" data-tone="letter" data-wide
              aria-pressed={target.active} onClick={target.onSelect}>
              <span className="truncate">{target.label}</span>
            </button>
          ))}
          {failed ? <span className="triage-stepbar-title">{t('clipTriage.diverSearchError')}</span>
            : showRecent && !targets ? everyone.slice(0, 4).map((diver) => (
              <button key={diver.id} type="button" className="triage-stepbar-pill" data-tone="diver"
                aria-pressed={selectedIds.includes(diver.id)} onClick={() => pick(diver)}>
                <span className="truncate">{diver.display_name}</span>
              </button>
            ))
              : !targets && <span className="triage-stepbar-title">{t('clipTriage.journey.initial')}</span>}
        </div>
        {close}
      </div>
    )
    row = (
      <div className="triage-stepbar-row">
        {GROUPS.map((letters, index) => (
          <button
            key={letters}
            type="button"
            className="triage-stepbar-key"
            data-group
            disabled={!counts[index]}
            onClick={() => { setGroup(index); setLetter(null) }}
          >
            {GROUP_LABEL[letters] ?? letters}
          </button>
        ))}
        <button type="button" className="triage-stepbar-key" data-erase aria-label={t('clipTriage.journey.typeName')} onClick={() => setTyping(true)}>
          <Keyboard size={18} aria-hidden />
        </button>
      </div>
    )
  } else {
    const inGroup = everyone.filter((diver) => groupOf(initial(diver)) === group)
    const letters = Array.from(new Set(inGroup.map(initial))).sort()
    const shown = letter ? inGroup.filter((diver) => initial(diver) === letter) : inGroup
    head = (
      <div className="triage-stepbar-head">
        <div className="triage-stepbar-recap">
          <button type="button" className="triage-stepbar-pill" data-tone="diver" aria-label={t('common.back')} onClick={() => setGroup(null)}>
            <ChevronLeft size={18} strokeWidth={2.75} aria-hidden />
          </button>
          {letters.length > 1 && letters.map((key) => (
            <button key={key} type="button" className="triage-stepbar-pill" data-tone="letter" aria-pressed={letter === key}
              onClick={() => setLetter(letter === key ? null : key)}>
              {key}
            </button>
          ))}
        </div>
        {close}
      </div>
    )
    row = (
      <div className="triage-stepbar-row" data-scroll={shown.length > 3 || undefined}>
        {shown.map(nameButton)}
      </div>
    )
  }

  return (
    <fieldset className="triage-stepbar" data-card="search" disabled={disabled} aria-label={t('clipTriage.searchDiver')}>
      {head}
      {row}
    </fieldset>
  )
}
