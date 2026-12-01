import { useEffect, useId, useRef, useState, type InputHTMLAttributes, type Ref } from 'react'
import { useTranslation } from 'react-i18next'
import { createClipTriageDiver, listClipTriageDivers, type TriageDiver } from '../../services/clipTriageApi'

import { rankDivers, searchText } from './diverTypeAhead'

type Suggestion = { id: string; label: string }

export function TriageAutocomplete({
  label, placeholder, value, options, onChange, onPick, onClose, autoFocus, maxLength,
  pickFirstOnEnter, inputProps, inputRef,
}: {
  label: string
  placeholder: string
  value: string
  options: Suggestion[]
  onChange: (value: string) => void
  onPick: (id: string) => void
  onClose?: () => void
  autoFocus?: boolean
  maxLength: number
  pickFirstOnEnter?: boolean
  inputProps?: InputHTMLAttributes<HTMLInputElement> & { 'data-triage-code'?: 'true' }
  inputRef?: Ref<HTMLInputElement>
}) {
  const listId = useId()
  const [open, setOpen] = useState(Boolean(autoFocus))
  const [focusedId, setFocusedId] = useState<string | null>(null)
  const focusedIndex = options.findIndex((item) => item.id === focusedId)
  const expanded = open && options.length > 0

  const pick = (id: string) => {
    setOpen(false)
    setFocusedId(null)
    onPick(id)
  }

  return (
    <div className="triage-autocomplete" onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) {
        setOpen(false)
        setFocusedId(null)
      }
    }}>
      <input
        {...inputProps}
        ref={inputRef}
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={expanded}
        aria-controls={expanded ? listId : undefined}
        aria-activedescendant={expanded && focusedIndex >= 0 ? `${listId}-${focusedIndex}` : undefined}
        aria-label={label}
        placeholder={placeholder}
        maxLength={maxLength}
        autoComplete="off"
        autoFocus={autoFocus}
        value={value}
        onFocus={() => setOpen(true)}
        onChange={(event) => {
          setOpen(true)
          setFocusedId(null)
          onChange(event.target.value)
        }}
        onKeyDown={(event) => {
          if (event.nativeEvent.isComposing) return
          if (event.key === 'Escape' && (open || onClose)) {
            event.preventDefault()
            event.stopPropagation()
            setOpen(false)
            onClose?.()
          } else if (options.length && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
            event.preventDefault()
            setOpen(true)
            const index = event.key === 'ArrowDown'
              ? (focusedIndex + 1) % options.length
              : (focusedIndex <= 0 ? options.length - 1 : focusedIndex - 1)
            setFocusedId(options[index].id)
            document.getElementById(`${listId}-${index}`)?.scrollIntoView?.({ block: 'nearest' })
          } else if (expanded && event.key === 'Enter' && (focusedIndex >= 0 || pickFirstOnEnter)) {
            event.preventDefault()
            event.stopPropagation()
            pick(options[Math.max(focusedIndex, 0)].id)
          }
        }}
      />
      {expanded && (
        <div id={listId} role="listbox" aria-label={label} className="triage-suggestions">
          {options.map((option, index) => (
            <button
              key={option.id}
              type="button"
              role="option"
              id={`${listId}-${index}`}
              aria-selected={index === focusedIndex}
              tabIndex={-1}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => pick(option.id)}
            >
              {option.label}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

export function TriageDiverPicker({
  roster, sessionId, canCreate, excludeDiverId, initialQuery = '', onPick, onClose,
}: {
  roster: TriageDiver[]
  excludeDiverId?: number
  initialQuery?: string
  sessionId: number | null
  canCreate?: boolean
  onPick: (diver: TriageDiver) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [value, setValue] = useState(initialQuery)
  const [lookup, setLookup] = useState<{ query: string; items: TriageDiver[]; failed?: boolean }>()
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState(false)
  const mounted = useRef(true)
  const query = value.trim()
  const normalized = searchText(query)
  const response = lookup?.query === query ? lookup : undefined
  const literalMatches = roster.filter((diver) =>
    normalized.split(' ').every((word) => searchText(diver.display_name).includes(word)))
  const fuzzyMatches = rankDivers(query, roster, 12)
  const items = Array.from(new Map(
    [...(response?.items ?? []), ...fuzzyMatches, ...literalMatches]
      .filter((diver) => diver.id !== excludeDiverId)
      .map((diver) => [diver.id, diver]),
  ).values()).slice(0, 12)
  const exactMatch = items.some((diver) => searchText(diver.display_name) === normalized)

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    if (!query) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void listClipTriageDivers({ q: query, session_id: sessionId, limit: 12 }, controller.signal)
        .then(({ items }) => {
          if (!controller.signal.aborted) setLookup({ query, items })
        })
        .catch(() => {
          if (!controller.signal.aborted) setLookup({ query, items: [], failed: true })
        })
    }, 150)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [query, sessionId])

  return (
    <div className="triage-picker">
      <TriageAutocomplete
        label={t('clipTriage.searchDiver')}
        placeholder={t('clipTriage.searchDiver')}
        value={value}
        options={items.map((diver) => ({ id: String(diver.id), label: diver.display_name }))}
        onChange={(text) => {
          setValue(text)
          setCreateError(false)
        }}
        onPick={(id) => {
          const item = items.find((diver) => String(diver.id) === id)
          if (item) onPick(item)
        }}
        onClose={onClose}
        maxLength={100}
        autoFocus
        pickFirstOnEnter
        inputProps={{ className: 'app-input w-full', disabled: creating }}
      />
      {response?.failed && <p role="status">{t('clipTriage.diverSearchError')}</p>}
      {response && !response.failed && !items.length && !canCreate && <p role="status">{t('clipTriage.noDiverMatch')}</p>}
      {canCreate && query && response && !response.failed && !exactMatch && (
        <button
          type="button"
          className="triage-diver-chip"
          disabled={creating}
          onClick={async () => {
            setCreating(true)
            setCreateError(false)
            try {
              const diver = await createClipTriageDiver(query)
              if (mounted.current) onPick(diver)
            } catch {
              if (mounted.current) setCreateError(true)
            } finally {
              if (mounted.current) setCreating(false)
            }
          }}
        >
          {t('clipTriage.createDiver', { name: query })}
        </button>
      )}
      {createError && <p role="alert">{t('clipTriage.createDiverError')}</p>}
    </div>
  )
}
