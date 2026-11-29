import { useBottomNotice } from '../navigation/useBottomNotice'
import { hasOpenOverlay, useModalOverlay } from '../utils/overlays'
import { useTranslation } from 'react-i18next'
import React, { createContext, useContext, useEffect, useRef, useState, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { ChevronDown, Sparkles, X } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { takeBootstrapSeed } from '../services/bootstrap'

export type UpdateNote = { id: string; date: string; title: string; body: string }
type Manifest = { schema: number; version: string; frontend_sha: string; notes: UpdateNote[] }
type ReadState = { seen: string[]; lastShown: number }
const DAY = 24 * 60 * 60 * 1000
const buildSha = import.meta.env.VITE_APP_SHA || 'dev'
const Context = createContext({ open: () => {}, unread: false })

export function parseManifest(value: unknown): Manifest | null {
  if (!value || typeof value !== 'object') return null
  const m = value as Manifest
  if (m.schema !== 1 || typeof m.frontend_sha !== 'string' || !Array.isArray(m.notes) || m.notes.length > 100) return null
  const ids = new Set<string>()
  for (const n of m.notes) {
    if (!n || typeof n.id !== 'string' || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(n.id) || ids.has(n.id)
      || typeof n.title !== 'string' || !n.title.trim() || n.title.length > 100
      || typeof n.body !== 'string' || !n.body.trim() || n.body.length > 600
      || typeof n.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(n.date)) return null
    ids.add(n.id)
  }
  return { schema: m.schema, version: typeof m.version === 'string' ? m.version : '', frontend_sha: m.frontend_sha, notes: m.notes }
}

export function readState(key: string): ReadState | null {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return { seen: [], lastShown: 0 }
    const state = JSON.parse(raw) as ReadState
    if (!Array.isArray(state.seen) || !state.seen.every(id => typeof id === 'string')
      || !Number.isFinite(state.lastShown) || state.lastShown < 0) return null
    return state
  } catch { return null }
}

export function WhatsNewProvider({ children }: { children: React.ReactNode }) {
  const { user } = useAuth()
  // Account changes remount all request/state boundaries, including pending fetches.
  return user ? <AccountUpdates key={user.user_id} accountId={user.user_id}>{children}</AccountUpdates> : <>{children}</>
}

function AccountUpdates({ accountId, children }: { accountId: number; children: React.ReactNode }) {
  const { t } = useTranslation()
  const key = `dive-analyser:updates:v1:${accountId}`
  const [manifest, setManifest] = useState<Manifest | null>(null)
  const [state, setState] = useState(() => readState(key))
  const [toast, setToast] = useState<UpdateNote[] | null>(null)
  const [panel, setPanel] = useState<Manifest | null>(null)
  const [tick, setTick] = useState(0)
  const toastRef = useRef(toast)
  toastRef.current = toast
  const compatible = !manifest?.frontend_sha || buildSha === 'dev' || manifest.frontend_sha === buildSha
  const noticeElement = useRef<HTMLDivElement>(null)
  const showNotice = useBottomNotice(noticeElement, !!toast && compatible)
  const unread = !!manifest?.notes.some(note => !state?.seen.includes(note.id))

  useEffect(() => {
    if (toast && (!compatible || toast.some(note => !manifest?.notes.some(active => active.id === note.id)))) setToast(null)
  }, [manifest, compatible, toast])

  useEffect(() => {
    const abort = new AbortController()
    let loading = false
    let seeded = takeBootstrapSeed<unknown>('updates', accountId)
    const load = async () => {
      if (loading || document.visibilityState === 'hidden') return
      if (seeded !== undefined) {
        const parsed = parseManifest(seeded)
        seeded = undefined
        if (parsed) { setManifest(parsed); return }
      }
      loading = true
      try {
        const response = await fetch('/api/v1/updates', { credentials: 'same-origin', cache: 'no-store', signal: abort.signal })
        if (!response.ok) {
          if (!abort.signal.aborted) { setManifest(null); setToast(null) }
          return
        }
        const parsed = parseManifest(await response.json())
        if (parsed && !abort.signal.aborted) setManifest(parsed)
      } catch { /* Updates never block the workspace. */ }
      finally { loading = false }
    }
    const refresh = () => { void load(); setTick(n => n + 1) }
    const storage = (event: StorageEvent) => {
      if (event.key === key || event.key === null) {
        const next = readState(key)
        setState(next)
        if (next && toastRef.current?.every(note => next.seen.includes(note.id))) setToast(null)
      }
    }
    const playing = () => setToast(null)
    refresh()
    // Release notes only change on deploys; focus/visibility refreshes catch
    // them promptly without polling a ~14 KB manifest every minute while idle.
    const timer = window.setInterval(refresh, 30 * 60_000)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('storage', storage)
    document.addEventListener('play', playing, true)
    return () => {
      abort.abort(); clearInterval(timer)
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
      window.removeEventListener('storage', storage)
      document.removeEventListener('play', playing, true)
    }
  }, [key, accountId])

  useEffect(() => {
    if (!manifest || !compatible || toast || panel || document.visibilityState === 'hidden') return
    // Web Locks serializes the persistent cooldown claim across tabs. Without
    // durable storage/locks, keep manual history and suppress automatic hints.
    if (!navigator.locks) return
    let cancelled = false
    void navigator.locks.request(key, () => {
      if (cancelled || document.visibilityState === 'hidden'
        || Array.from(document.querySelectorAll('video')).some(video => !video.paused)
        || hasOpenOverlay()) return
      const latest = readState(key)
      if (!latest || Date.now() - latest.lastShown < DAY) return
      const pending = manifest.notes.filter(note => !latest.seen.includes(note.id))
      if (!pending.length) return
      const claimed = { ...latest, lastShown: Date.now() }
      try {
        localStorage.setItem(key, JSON.stringify(claimed))
        setState(claimed)
        setToast(pending)
      } catch { /* No repeated hints when persistence is unavailable. */ }
    }).catch(() => {})
    return () => { cancelled = true }
  }, [manifest, compatible, toast, panel, tick, key])

  const acknowledge = (notes: UpdateNote[]) => {
    const save = () => {
      const latest = readState(key)
      if (!latest) return
      const next = { ...latest, seen: Array.from(new Set([...latest.seen, ...notes.map(note => note.id)])) }
      try { localStorage.setItem(key, JSON.stringify(next)); setState(next) } catch { setState(null) }
    }
    // Reads and cooldown claims use the same cross-tab lock so neither can
    // overwrite the other tab's newly acknowledged IDs or display timestamp.
    if (navigator.locks) void navigator.locks.request(key, save).catch(() => setState(null))
    else save()
  }
  const dismiss = () => { if (toast) acknowledge(toast); setToast(null) }
  const open = () => {
    const snapshot = manifest || { schema: 1, version: '', frontend_sha: '', notes: [] }
    setPanel(snapshot)
    if (compatible) acknowledge(snapshot.notes)
    setToast(null)
  }
  // Freeze the catalog while reading; newly arrived notes stay unread.
  const openToast = () => {
    if (!toast || !compatible) { open(); return }
    acknowledge(toast)
    setPanel({ schema: 1, version: manifest?.version || '', frontend_sha: manifest?.frontend_sha || '', notes: [...toast, ...(manifest?.notes.filter(note => !toast.some(t => t.id === note.id)) || [])] })
    setToast(null)
  }
  const closePanel = useCallback(() => setPanel(null), [])

  return <Context.Provider value={{ open, unread: unread || !compatible }}>
    {children}
    {toast && compatible && showNotice && <div ref={noticeElement} role="status" className="mobile-bottom-notice fixed bottom-[calc(1.25rem+var(--mobile-nav-offset,0px))] left-4 right-4 z-40 border border-app-strong border-l-2 border-l-[var(--app-accent)] bg-app-panel p-3 shadow-lg rounded-xl sm:left-auto sm:right-6 sm:w-[410px]">
      <div className="flex items-center justify-between gap-3">
        <button onClick={openToast} className="min-h-11 text-left text-sm font-semibold text-app-accent">{t('whatsNew.seeWhatsNew')}</button>
        <button aria-label={t('whatsNew.dismissHint')} onClick={dismiss} className="-mr-2 -mt-2 flex h-11 w-11 shrink-0 items-center justify-center bg-transparent text-app-muted"><X className="h-5 w-5" /></button>
      </div>
      {toast.length === 1 && <p className="mt-1 text-sm text-app-muted">{t(`releaseNotes.${toast[0].id}.title`, { defaultValue: toast[0].title })}</p>}
    </div>}
    {panel && <UpdatePanel manifest={panel} compatible={buildSha === 'dev' || !panel.frontend_sha || panel.frontend_sha === buildSha} close={closePanel} />}
  </Context.Provider>
}

export function WhatsNewButton({ compact = false }: { compact?: boolean }) {
  const { open, unread } = useContext(Context)
  const { t } = useTranslation()
  return <button data-testid="whats-new-button" aria-label={t('whatsNew.buttonAria')} onClick={open} className={`flex min-h-11 items-center gap-2 rounded-xl border border-app px-3 text-sm text-app-accent ${compact ? '' : 'w-full text-left hover:bg-app-panel'}`}>
    <Sparkles className="h-4 w-4 shrink-0" /><span className={compact ? 'hidden sm:inline' : ''}>{t('whatsNew.title')}</span>{unread && <span aria-label={t('whatsNew.unread')} className="ml-auto h-1.5 w-1.5 shrink-0 rounded-full bg-app-accent" />}
  </button>
}

function UpdatePanel({ manifest, compatible, close }: { manifest: Manifest; compatible: boolean; close: () => void }) {
  const { t } = useTranslation()
  const ref = useRef<HTMLElement>(null)
  const overlayRef = useRef<HTMLDivElement>(null)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  useModalOverlay(ref, { layer: 70, isolationRef: overlayRef, initialFocus: () => ref.current?.querySelector<HTMLButtonElement>('button') ?? null, onClose: close,
    fallbackFocus: () => Array.from(document.querySelectorAll<HTMLButtonElement>('[data-testid="whats-new-button"]'))
      .find(button => button.getClientRects().length > 0) || document.getElementById('main-content'),
  })
  const [latest, ...history] = manifest.notes
  // Fixed-height column: header and the closing action never move, only the
  // catalog between them scrolls, so both exits stay reachable on small screens.
  return createPortal(<div ref={overlayRef} className="fixed inset-0 z-[70]">
    <div className="absolute inset-0 bg-black/60" onClick={close} aria-hidden="true" />
    <section ref={ref} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby="updates-title" className="absolute inset-y-0 right-0 flex w-full flex-col border-l border-app-strong bg-app-panel shadow-2xl sm:w-[450px]">
      <header className="flex shrink-0 items-center justify-between gap-3 border-b border-app px-5 py-3 sm:px-8 sm:py-4">
        <div className="min-w-0">
          <h2 id="updates-title" className="text-xs font-semibold uppercase tracking-[0.16em] text-app-muted">{t('whatsNew.title')}</h2>
          {manifest.version && <p className="mt-1 text-[11px] tabular-nums text-app-muted">{t('whatsNew.version', { version: manifest.version })}</p>}
        </div>
        <button aria-label={t('whatsNew.close')} onClick={close} className="flex h-11 w-11 shrink-0 items-center justify-center bg-transparent text-app-muted"><X className="h-5 w-5" /></button>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 py-6 sm:px-8">
        {!compatible ? <>
          <h3 className="mb-3 text-2xl font-semibold">{t('whatsNew.newerVersion')}</h3>
          <p className="text-sm text-app-muted">{t('whatsNew.reloadHint')}</p>
          <button className="mt-6 min-h-11 bg-app-accent px-4 font-semibold text-[#0d211c]" onClick={() => window.location.reload()}>{t('whatsNew.reloadApp')}</button>
        </> : latest ? <>
          <article className="border-b border-app pb-6">
            <p className="mb-3 text-[11px] uppercase tracking-[0.14em] text-app-accent">{latest.date} · {t('whatsNew.latestUpdate')}</p>
            <h3 className="mb-3 text-2xl font-semibold">{t(`releaseNotes.${latest.id}.title`, { defaultValue: latest.title })}</h3>
            <p className="whitespace-pre-line text-sm leading-6 text-app-muted">{t(`releaseNotes.${latest.id}.body`, { defaultValue: latest.body })}</p>
          </article>
          {history.length > 0 && <section aria-label={t('whatsNew.previousUpdates')}>
            <h3 className="pb-1 pt-7 text-[11px] font-semibold uppercase tracking-[0.14em] text-app-muted">{t('whatsNew.previousUpdates')}</h3>
            {history.map(note => <HistoryEntry key={note.id} note={note} expanded={expandedId === note.id}
              onToggle={() => setExpandedId(current => current === note.id ? null : note.id)} />)}
          </section>}
        </> : <p className="text-sm text-app-muted">{t('whatsNew.noNotes')}</p>}
      </div>
      <footer className="shrink-0 border-t border-app px-5 pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-3 sm:px-8 sm:py-4">
        <button onClick={close} className="min-h-11 w-full bg-app-accent px-4 text-sm font-semibold text-[#0d211c]">{t('whatsNew.gotIt')}</button>
      </footer>
    </section>
  </div>, document.body)
}

// Older notes collapse into scannable rows (date + title); the body expands on
// demand inside an accordion so the history never becomes a wall of paragraphs.
function HistoryEntry({ note, expanded, onToggle }: { note: UpdateNote; expanded: boolean; onToggle: () => void }) {
  const { t } = useTranslation()
  const bodyId = `update-note-${note.id}`
  return <article className="border-b border-app">
    <h3>
      <button type="button" aria-expanded={expanded} aria-controls={bodyId} onClick={onToggle}
        className="flex min-h-11 w-full items-center justify-between gap-3 py-3.5 text-left">
        <span className="min-w-0 flex-1">
          <span className="block text-[11px] uppercase tracking-[0.14em] text-app-muted">{note.date}</span>
          <span className="mt-1 block text-[15px] font-semibold">{t(`releaseNotes.${note.id}.title`, { defaultValue: note.title })}</span>
        </span>
        <ChevronDown aria-hidden="true" className={`h-4 w-4 shrink-0 text-app-muted transition-transform ${expanded ? 'rotate-180' : ''}`} />
      </button>
    </h3>
    <div id={bodyId}>{expanded && <p className="whitespace-pre-line pb-4 text-sm leading-6 text-app-muted">{t(`releaseNotes.${note.id}.body`, { defaultValue: note.body })}</p>}</div>
  </article>
}
