import './preferences.css'
import { api } from "../services/api"
import MemberAvatar from '../components/MemberAvatar'
import AvatarManager from '../components/AvatarManager'
import React, { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { ArrowLeft, Bell, BookOpen, Camera, Check, ChevronRight, Gauge, Globe, Globe2, ShieldCheck, History, ImageDown, KeyRound, LogOut, Sparkles, UserRound } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../contexts/AuthContext'
import { runSessionMutation } from '../contexts/sessionMutex'
import { LANGUAGES, useLang } from '../i18n/I18nProvider'
import type { LanguageCode } from '../i18n/prefs'
import ActivitySection from '../components/activity/ActivitySection'
import PushOptInSection from '../components/PushOptInSection'
import ForYouSettings from '../components/for-you/ForYouSettings'
import PhotosAutosaveSettings from '../components/photos-autosave/PhotosAutosaveSettings'
import { getDiverScore, type DiverScore } from '../services/activityApi'
import {
  getNotificationPrefs,
  setNotificationPref as putNotificationPref,
} from '../services/notificationsApi'
import { getBatchEmailPref, setBatchEmailPref } from '../services/depositsApi'
import { MobileShellActions } from '../navigation/mobileShellActions'
import ConfirmDialog from '../components/workspace/ConfirmDialog'
import usePhone from '../components/workspace/usePhone'
import Toast from '../components/workspace/Toast'

/** Initials for the avatar. Trims and falls back to the email local part. */
export function initials(name: string, fallbackEmail = ''): string {
  const source = name.trim() || fallbackEmail.split('@')[0] || '?'
  const parts = source.split(/\s+/).filter(Boolean)
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
}

const PREFS_KEY = 'dive-analyser.prefs.v1'

/**
 * Server-backed in-app alert types (PR2). The backend owns defaults and
 * state; localStorage is only a fallback cache when the API is down.
 * Order mirrors the server DEFAULTS map.
 */
export const SERVER_NOTIF_TYPES = [
  'new_video',
  'video_ready',
  'new_comment',
  'comment_reply',
  'direct_message',
  'milestone',
  'sync_error',
  'guest_activity',
  // Calendar alerts: exposed by the server (and shown here) only when the
  // calendar feature is on; defaults mirror the backend CALENDAR_DEFAULTS.
  'calendar_invitation',
  'calendar_change',
  'calendar_reminder',
  'calendar_group_reminder',
  'calendar_follow',
] as const


export type ServerNotifType = (typeof SERVER_NOTIF_TYPES)[number]

export const SERVER_NOTIF_DEFAULTS: Record<ServerNotifType, boolean> = {
  new_video: true,
  video_ready: true,
  new_comment: true,
  comment_reply: true,
  direct_message: true,
  milestone: true,
  sync_error: true,
  guest_activity: false,
  calendar_invitation: true,
  calendar_change: true,
  calendar_reminder: true,
  calendar_group_reminder: false,
  calendar_follow: true,
}

const SERVER_PREFS_CACHE_KEY = 'dive-analyser.notif-prefs.server.v1'

/**
 * Per-account fallback cache. The key includes the user id so an API
 * outage after switching accounts never shows the previous account's
 * settings. The pre-existing global key is intentionally not read: it may
 * hold another account's values, and the server repopulates the per-user
 * entry on the next successful sync.
 */
function serverPrefsCacheKey(userId: number | string | undefined): string {
  return userId == null ? SERVER_PREFS_CACHE_KEY : `${SERVER_PREFS_CACHE_KEY}:${String(userId)}`
}

function loadServerFallback(userId?: number | string): Record<ServerNotifType, boolean> {
  const fallback = { ...SERVER_NOTIF_DEFAULTS }
  try {
    const raw = localStorage.getItem(serverPrefsCacheKey(userId))
    if (raw) return { ...fallback, ...(JSON.parse(raw) as Partial<Record<ServerNotifType, boolean>>) }
    // One-time migration: the old per-device `milestoneAlerts` seeds the
    // server `milestone` type until the server answers.
    const legacyRaw = localStorage.getItem(PREFS_KEY)
    if (legacyRaw) {
      const legacy = JSON.parse(legacyRaw) as { milestoneAlerts?: boolean }
      if (typeof legacy.milestoneAlerts === 'boolean') fallback.milestone = legacy.milestoneAlerts
    }
  } catch {
    // Private browsing etc: defaults simply don't persist.
  }
  return fallback
}

/**
 * Server notification preferences. The server is the source of truth;
 * the local cache (seeded once from the legacy `milestoneAlerts` toggle)
 * only covers API outages. Unconfirmed values stay read-only until retry.
 */
function useServerNotifPrefs(active: boolean, userId?: number | string): {
  prefs: Record<ServerNotifType, boolean>
  loaded: boolean
  busy: ReadonlySet<ServerNotifType>
  /** The switches whose last save failed: each message shows in its own row. */
  failed: ReadonlySet<ServerNotifType>
  error: string
  retry: () => void
  setPref: (type: ServerNotifType, next: boolean) => Promise<void>
} {
  const { t } = useTranslation()
  const cacheKey = serverPrefsCacheKey(userId)
  const [prefs, setPrefs] = useState<Record<ServerNotifType, boolean>>(() => loadServerFallback(userId))
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState<ReadonlySet<ServerNotifType>>(() => new Set())
  const [error, setError] = useState('')
  const [failed, setFailed] = useState<ReadonlySet<ServerNotifType>>(() => new Set())
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!active || loaded) return
    setError('')
    let alive = true
    getNotificationPrefs()
      .then(async data => {
        if (!alive) return
        const prefs = data?.prefs ?? {}
        const explicit = Array.isArray(data?.explicit) ? data.explicit : []
        const next = { ...SERVER_NOTIF_DEFAULTS }
        for (const type of SERVER_NOTIF_TYPES) {
          if (typeof prefs[type] === 'boolean') next[type] = prefs[type]
        }
        // One-time push: a legacy per-device `milestoneAlerts` seeds the
        // server `milestone` type only when the server holds no explicit
        // override for it. An explicit server row always wins (it may come
        // from another device), so the legacy value must not overwrite it.
        // The local flag is set after a successful PUT *or* after skipping
        // for an explicit override — in both cases this device must never
        // migrate again. A failed PUT leaves the flag unset to retry next
        // sync. Only the key present in the stored blob counts (not the
        // in-memory default).
        const markMigrated = () => {
          try {
            const rawCurrent = localStorage.getItem(PREFS_KEY)
            const stored = rawCurrent ? (JSON.parse(rawCurrent) as Record<string, unknown>) : {}
            localStorage.setItem(
              PREFS_KEY,
              JSON.stringify({ ...stored, milestoneMigrated: true }),
            )
          } catch {
            // Flag write is best-effort; a miss simply retries next sync.
          }
        }
        try {
          const rawLegacy = localStorage.getItem(PREFS_KEY)
          if (rawLegacy) {
            const parsed = JSON.parse(rawLegacy) as Record<string, unknown>
            if (
              parsed.milestoneMigrated !== true &&
              typeof parsed.milestoneAlerts === 'boolean'
            ) {
              if (explicit.includes('milestone')) {
                markMigrated()
              } else {
                try {
                  const saved = await putNotificationPref(
                    'milestone',
                    parsed.milestoneAlerts,
                  )
                  if (!alive) return
                  next.milestone = !!saved.enabled
                } catch {
                  // PUT failed: keep the server values on screen, leave the
                  // flag unset so the next sync retries.
                  if (!alive) return
                  setPrefs(next)
                  setLoaded(true)
                  try {
                    localStorage.setItem(cacheKey, JSON.stringify(next))
                  } catch {
                    // Cache is best-effort; the server already holds the truth.
                  }
                  return
                }
                markMigrated()
              }
            }
          }
        } catch {
          // Corrupt blob: keep the server values.
        }
        if (!alive) return
        setPrefs(next)
        setLoaded(true)
        try {
          localStorage.setItem(cacheKey, JSON.stringify(next))
        } catch {
          // Cache is best-effort; the server already holds the truth.
        }
      })
      .catch(() => {
        if (!alive) return
        setError(t('account.notifLoadError'))
      })
    return () => {
      alive = false
    }
  }, [active, loaded, cacheKey, t, attempt])
  const setPref = async (type: ServerNotifType, next: boolean) => {
    const previous = prefs[type]
    setPrefs(prev => ({ ...prev, [type]: next }))
    setBusy(current => new Set(current).add(type))
    // Only this row's error goes: another switch may still be showing its own.
    setFailed(current => { if (!current.has(type)) return current; const kept = new Set(current); kept.delete(type); return kept })
    try {
      const saved = await putNotificationPref(type, next)
      const value = !!saved.enabled
      setPrefs(prev => ({ ...prev, [type]: value }))
      try {
        const raw = localStorage.getItem(cacheKey)
        const stored = raw ? (JSON.parse(raw) as Record<string, unknown>) : {}
        localStorage.setItem(cacheKey, JSON.stringify({ ...stored, [type]: value }))
      } catch {
        // Cache is best-effort; the server already holds the truth.
      }
    } catch {
      setPrefs(prev => ({ ...prev, [type]: previous }))
      setFailed(current => new Set(current).add(type))
    } finally {
      setBusy(current => { const next = new Set(current); next.delete(type); return next })
    }
  }
  return { prefs, loaded, busy, failed, error, setPref, retry: () => setAttempt(n => n + 1) }
}

function EmailToggle({ session = false }: { session?: boolean }) {
  const { t } = useTranslation()
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const label = t(session ? 'account.notifGroupEmails' : 'deposits.emailToggle')
  useEffect(() => {
    let live = true
    setError(false)
    const request = session
      ? api.get('/api/v1/session-preferences').then(r => r.data.enabled)
      : getBatchEmailPref()
    request.then(value => {
      if (typeof value !== 'boolean') throw new Error('Missing preference')
      if (live) setEnabled(value)
    }).catch(() => { if (live) setError(true) })
    return () => { live = false }
  }, [attempt, session])

  async function toggle() {
    if (enabled === null || busy) return
    setBusy(true)
    setError(false)
    try {
      if (session) {
        await api.put('/api/v1/session-preferences', { enabled: !enabled })
        setEnabled(!enabled)
      } else setEnabled(await setBatchEmailPref(!enabled))
    } catch {
      setError(true)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="pref-row">
      <div>
        <b>{label}</b>
        {!session && <small>{t('deposits.emailToggleDesc')}</small>}
        {error && <small className="pref-row-error" aria-live="polite">
          {t(enabled === null ? 'settings.unavailable' : 'account.notifSaveError')}
        </small>}
      </div>
      {enabled === null && error
        ? <button type="button" className="ws-link" onClick={() => setAttempt(n => n + 1)}>{t('common.retry')}</button>
        : <Toggle checked={enabled === true} onChange={toggle} label={label} disabled={enabled === null} busy={busy} />}
    </div>
  )
}

function Toggle({
  checked,
  onChange,
  label,
  disabled = false,
  busy = false,
}: {
  checked: boolean
  onChange: () => void
  label: string
  disabled?: boolean
  /** A write for this switch is in flight: it shows it, the others stay usable. */
  busy?: boolean
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      aria-disabled={disabled || busy || undefined}
      aria-busy={busy || undefined}
      onClick={() => { if (!busy) onChange() }}
      disabled={disabled}
      className="pref-switch"
    >
      <span aria-hidden />
    </button>
  )
}


const sections = [
  { id: 'profile', labelKey: 'account.sections.profile', icon: UserRound },
  { id: 'photo', labelKey: 'settings.photo', icon: Camera },
  { id: 'score', labelKey: 'account.diverScore.title', icon: Gauge },
  { id: 'activity', labelKey: 'account.sections.activity', icon: History },
  { id: 'notifications', labelKey: 'account.notifications', icon: Bell },
  { id: 'forYou', labelKey: 'forYou.title', icon: Sparkles },
  { id: 'photos', labelKey: 'photosAutosave.section', icon: ImageDown },
  { id: 'language', labelKey: 'settings.language', icon: Globe },
  { id: 'fediverse', labelKey: 'account.fediverse.section', icon: Globe2 },
  { id: 'security', labelKey: 'account.security', icon: KeyRound },
] as const

type SectionId = (typeof sections)[number]['id']
const groups: { labelKey: string; ids: SectionId[] }[] = [
  { labelKey: 'account.groups.you', ids: ['photo', 'score', 'activity'] },
  { labelKey: 'account.groups.preferences', ids: ['notifications', 'forYou', 'photos', 'language'] },
  { labelKey: 'account.groups.sharing', ids: ['fediverse', 'security'] },
]

/** Phones show one screen at a time; wider screens keep the list beside it. */
function LanguageSection() {
  const { t } = useTranslation()
  const { language, setLanguage } = useLang()
  return (
    <section aria-label={t('settings.language')} className="pref-group">
      <h2 className="pref-pane-title">{t('settings.language')}</h2>
      <p className="ws-lede">{t('settings.languageDesc')}</p>
      <div className="pref-languages" role="radiogroup" aria-label={t('settings.language')}>
        {LANGUAGES.map(option => {
          const selected = language === option.value
          return (
            <label key={option.value}>
              <input
                type="radio"
                name="app-language"
                value={option.value}
                checked={selected}
                onChange={() => setLanguage(option.value as LanguageCode)}
              />
              <span>{option.labelKey ? t(option.labelKey) : option.label}</span>
              <Check size={20} aria-hidden />
            </label>
          )
        })}
      </div>
    </section>
  )
}

/**
 * Account-aggregate diver score (0-100 composite): performance from received
 * votes (automatic matchmaking + manual jury), judging from dives evaluated,
 * community from likes/comments sent and received. Stays hidden when the API
 * is unreachable or returns an unexpected shape.
 */
function useDiverScore() {
  const [score, setScore] = useState<DiverScore | null>(null)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    let alive = true
    // Deferred so a missing fetch (or any sync throw) becomes a rejection.
    Promise.resolve()
      .then(() => getDiverScore())
      .then(data => {
        if (!alive) return
        if (Number.isFinite(data?.score) && [data.performance, data.judging, data.community]
          .every(row => Number.isFinite(row?.points) && Number.isFinite(row?.weight))) setScore(data)
        setLoaded(true)
      })
      .catch(() => {
        if (alive) setLoaded(true)
      })
    return () => {
      alive = false
    }
  }, [])
  return { score, loaded }
}

function DiverScoreSection({ score, loaded }: { score: DiverScore | null; loaded: boolean }) {
  const { t, i18n } = useTranslation()
  if (!score) return (
    <section aria-label={t('account.diverScore.title')} className="pref-group pref-score">
      <h2 className="pref-pane-title">{t('account.diverScore.title')}</h2>
      <p className="ws-lede" role={loaded ? undefined : 'status'}>{loaded ? t('account.diverScore.unavailable') : t('common.loading')}</p>
    </section>
  )
  const rows = [
    {
      label: t('account.diverScore.performance', {
        mean: score.performance.mean_score != null ? score.performance.mean_score.toLocaleString(i18n.language, { minimumFractionDigits:1, maximumFractionDigits:1 }) : '—',
        count: score.performance.rating_count,
      }),
      points: score.performance.points,
      weight: score.performance.weight,
    },
    {
      label: t('account.diverScore.judging', { count: score.judging.evaluated_dives }),
      points: score.judging.points,
      weight: score.judging.weight,
    },
    {
      label: t('account.diverScore.community', { count: score.community.interactions }),
      points: score.community.points,
      weight: score.community.weight,
    },
  ]
  return (
    <section aria-label={t('account.diverScore.title')} className="pref-group pref-score">
      <h2 className="pref-pane-title">{t('account.diverScore.title')}</h2>
      <p className="pref-score-value" aria-live="polite">
        {score.score.toLocaleString(i18n.language)}<span> / 100</span>
        {score.provisional && <em>{t('account.diverScore.provisional')}</em>}
      </p>
      <p className="ws-lede">{t('account.diverScore.subtitle')}</p>
      <ul>
        {rows.map(row => (
          <li key={row.label}>
            <div>
              <span>{row.label}</span>
              <span>{row.points.toLocaleString(i18n.language)} / {row.weight.toLocaleString(i18n.language)}</span>
            </div>
            <div role="progressbar" aria-label={row.label} aria-valuenow={row.points} aria-valuemin={0} aria-valuemax={row.weight}>
              <i style={{ width: `${row.weight ? Math.min(100, (row.points / row.weight) * 100) : 0}%` }} />
            </div>
          </li>
        ))}
      </ul>
    </section>
  )
}

/**
 * Global fediverse opt-in (Option 1: manual cross-post only, default OFF).
 * Server is the source of truth; turning it ON never publishes history —
 * each public dive still needs its own per-dive opt-in.
 */
function useFediverseEnabled(active: boolean): {
  enabled: boolean
  loaded: boolean
  busy: boolean
  error: string
  retry: () => void
  setEnabled: (next: boolean) => Promise<void>
} {
  const { t } = useTranslation()
  const [enabled, setEnabledState] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!active || loaded) return
    setError('')
    let alive = true
    fetch('/api/v1/fediverse/settings', { credentials: 'same-origin' })
      .then(async res => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const data = await res.json()
        if (alive) {
          setEnabledState(!!data.enabled)
          setLoaded(true)
        }
      })
      .catch(() => {
        if (alive) {
          setError(t('account.fediverse.errorLoad'))
        }
      })
    return () => {
      alive = false
    }
  }, [active, loaded, attempt, t])
  const setEnabled = async (next: boolean) => {
    setBusy(true)
    setError('')
    try {
      const res = await fetch('/api/v1/fediverse/settings', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: next }),
      })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = await res.json()
      setEnabledState(!!data.enabled)
    } catch {
      setError(t('account.fediverse.errorSave'))
    } finally {
      setBusy(false)
    }
  }
  return { enabled, loaded, busy, error, setEnabled, retry: () => setAttempt(n => n + 1) }
}

export default function Account() {
  const { user } = useAuth()
  return <AccountSettings key={user?.user_id} />
}

function AccountSettings() {
  const { user, signOut, refresh } = useAuth()
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const requested = params.get('section')
  const requestedSection: SectionId = sections.find(item => item.id === requested)?.id ?? 'profile'
  const { language } = useLang()
  const currentLanguage = LANGUAGES.find(option => option.value === language)!
  const phone = usePhone()
  // Beside the list the score lives on the profile pane, so its deep link opens there.
  const section: SectionId = !phone && requestedSection === 'score' ? 'profile' : requestedSection
  // A link to the score lands on it, not at the top of the profile pane.
  React.useEffect(() => {
    if (phone || requestedSection !== 'score') return
    const target = document.getElementById('pref-score')
    // Only as far as needed: the page title stays when the score already shows.
    target?.scrollIntoView({ block: 'nearest' })
    target?.focus({ preventScroll: true })
  }, [phone, requestedSection])
  // Where the list was when a section opened, to come back to the same row.
  const listScroll = React.useRef(0)
  const open = (id: SectionId) => {
    if (section === id) return
    if (section === 'profile') listScroll.current = window.scrollY
    // Phones open a screen you can go Back from. Beside the list, Back leaves Account.
    setParams(id === 'profile' ? {} : { section: id }, phone ? { state: { fromAccount: section === 'profile' } } : { replace: true })
  }
  const goBack = () => {
    if (location.state?.fromAccount) navigate(-1)
    else setParams({}, { replace: true })
  }
  const heading = React.useRef<HTMLHeadingElement>(null)
  const firstSection = React.useRef(true)
  React.useLayoutEffect(() => {
    if (!phone) return
    if (section !== 'profile') window.scrollTo(0, 0)
    else if (!firstSection.current) window.scrollTo(0, listScroll.current)
    if (!firstSection.current) heading.current?.focus({ preventScroll: true })
    firstSection.current = false
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [section])
  const score = useDiverScore()
  const [confirmSignOut, setConfirmSignOut] = useState(false)
  const [signingOut, setSigningOut] = useState(false)

  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  useEffect(() => {
    if (section !== 'security') {
      setCurrentPassword('')
      setNewPassword('')
      setConfirm('')
      setMessage(null)
    }
  }, [section])
  const [busy, setBusy] = useState(false)

  const displayName = user?.display_name ?? user?.email ?? ''
  const isDiver = !user?.is_admin
  const fediverse = useFediverseEnabled(section === 'fediverse')
  const serverNotifs = useServerNotifPrefs(section === 'notifications', user?.user_id)

  const changePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    setMessage(null)
    if (newPassword !== confirm) {
      setMessage({ kind: 'error', text: t('account.errorMismatch') })
      return
    }
    if (newPassword.length < 10) {
      setMessage({ kind: 'error', text: t('account.errorTooShort') })
      return
    }
    setBusy(true)
    try {
      // Replaces the session cookie like login: serialize with logout so a
      // concurrent logout response cannot wipe the fresh cookie.
      const res = await runSessionMutation(() => fetch('/api/v1/auth/change-password', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
      }))
      if (!res.ok) {
        setMessage({
          kind: 'error',
          text: res.status === 401 ? t('account.errorWrongPassword') : t('account.errorChangeFailed'),
        })
        return
      }
      setCurrentPassword('')
      setNewPassword('')
      setConfirm('')
      setMessage({ kind: 'ok', text: t('account.passwordChanged') })
    } catch {
      setMessage({ kind: 'error', text: t('account.errorNetwork') })
    } finally {
      setBusy(false)
    }
  }

  const logout = async () => {
    setSigningOut(true)
    try {
      await signOut()
      navigate('/login', { replace: true })
    } finally { setSigningOut(false) }
  }
  const sectionLabel = t(sections.find(item => item.id === section)!.labelKey)
  const rowValue = (id: SectionId) => id === 'language' ? (currentLanguage.labelKey ? t(currentLanguage.labelKey) : currentLanguage.label)
    : id === 'score' ? (score.score ? `${score.score.score.toLocaleString(language === 'system' ? undefined : language)} / 100` : score.loaded ? '—' : '')
    : null
  const notifRow = (row: { type: ServerNotifType; label: string; desc: string }) => (
    <div key={row.type} className="pref-row">
      <div><b>{row.label}</b>{serverNotifs.failed.has(row.type)
        ? <small className="pref-row-error" role="alert">{t('account.notifSaveError')}</small>
        : <small>{row.desc}</small>}</div>
      <Toggle checked={serverNotifs.prefs[row.type]} label={row.label} disabled={!serverNotifs.loaded}
        busy={serverNotifs.busy.has(row.type)}
        onChange={() => void serverNotifs.setPref(row.type, !serverNotifs.prefs[row.type])} />
    </div>
  )
  const serverNotifRows: { type: ServerNotifType; label: string; desc: string }[] = [
    { type: 'new_video', label: t('account.notifNewVideo'), desc: t('account.notifNewVideoDesc') },
    { type: 'video_ready', label: t('account.notifVideoReady'), desc: t('account.notifVideoReadyDesc') },
    { type: 'new_comment', label: t('account.notifNewComment'), desc: t('account.notifNewCommentDesc') },
    { type: 'direct_message', label: t('messages.title'), desc: t('messages.notificationDesc') },
    { type: 'comment_reply', label: t('account.notifCommentReply'), desc: t('account.notifCommentReplyDesc') },
    { type: 'milestone', label: t('account.notifMilestones'), desc: t('account.notifMilestonesDesc') },
    { type: 'sync_error', label: t('account.notifSyncError'), desc: t('account.notifSyncErrorDesc') },
    { type: 'guest_activity', label: t('account.notifGuestActivity'), desc: t('account.notifGuestActivityDesc') },
  ]
  const calendarNotifRows: { type: ServerNotifType; label: string; desc: string }[] =
    user?.features?.calendar === true
      ? [
          { type: 'calendar_invitation', label: t('account.notifCalendarInvitation'), desc: t('account.notifCalendarInvitationDesc') },
          { type: 'calendar_change', label: t('account.notifCalendarChange'), desc: t('account.notifCalendarChangeDesc') },
          { type: 'calendar_reminder', label: t('account.notifCalendarReminder'), desc: t('account.notifCalendarReminderDesc') },
          { type: 'calendar_group_reminder', label: t('account.notifCalendarGroupReminder'), desc: t('account.notifCalendarGroupReminderDesc') },
          { type: 'calendar_follow', label: t('account.notifCalendarFollow'), desc: t('account.notifCalendarFollowDesc') },
        ]
      : []

  return (
    <div className="preferences" data-section={section}>
      <header className="workspace-title">
        {section !== 'profile' && <button className="ws-round pref-back" type="button" aria-label={t('account.backToAccount')} onClick={goBack}>
          <ArrowLeft size={23} aria-hidden />
        </button>}
        <h1 tabIndex={-1} ref={heading}>{phone && section !== 'profile' ? sectionLabel : t('account.title')}</h1>
        <MobileShellActions />
      </header>

      <div className="pref-layout">
        <nav className="pref-list" aria-label={t('account.sectionsAria')}>
          <button type="button" className="pref-home" onClick={() => open('profile')} aria-current={section === 'profile' ? 'page' : undefined}>
            <UserRound size={21} strokeWidth={1.8} aria-hidden /><span>{t('account.sections.profile')}</span>
          </button>
          {groups.map(group => <React.Fragment key={group.labelKey}>
            <h2 className="ws-label">{t(group.labelKey)}</h2>
            {group.ids.map(id => {
              const { labelKey, icon: Icon } = sections.find(item => item.id === id)!
              const value = rowValue(id)
              return <button key={id} type="button" data-section={id} onClick={() => open(id)} aria-current={section === id ? 'page' : undefined}>
                <Icon size={21} strokeWidth={1.8} aria-hidden />
                <span>{t(labelKey)}</span>
                {value !== null && <small>{value}</small>}
                <ChevronRight size={17} aria-hidden />
              </button>
            })}
          </React.Fragment>)}
          <h2 className="ws-label">{t('account.groups.more')}</h2>
          {!isDiver && <Link to="/admin" state={{ fromAccount: true }}>
            <ShieldCheck size={21} strokeWidth={1.8} aria-hidden /><span>{t('nav.administration')}</span><ChevronRight size={17} aria-hidden />
          </Link>}
          <Link to="/dives?onboarding=1">
            <BookOpen size={21} strokeWidth={1.8} aria-hidden /><span>{t('onboarding.reopen')}</span><ChevronRight size={17} aria-hidden />
          </Link>
          <button type="button" className="pref-logout" onClick={() => setConfirmSignOut(true)}>
            <LogOut size={21} strokeWidth={1.8} aria-hidden /><span>{t('account.signOut')}</span>
          </button>
        </nav>

        <div className="pref-content">
          {section === 'profile' && user && (
            <section aria-label={t('account.profileAria')}>
              <div className="pref-identity">
                <MemberAvatar member={user} size={phone ? 68 : 88} />
                <div>
                  <h2>{displayName}</h2>
                  <p title={user.email}>{user.email}</p>
                  <span>{isDiver ? t('roles.Diver') : t('roles.Administrator')}</span>
                </div>
              </div>
              <div className="pref-actions">
                <Link className="ws-btn is-primary" to={`/users/${user.user_id}?edit=1`}>{t('community.edit')}</Link>
                <Link className="ws-btn" to={`/users/${user.user_id}`}>{t('account.viewProfile')}</Link>
              </div>
              <div className="pref-desktop" id="pref-score" tabIndex={-1}><DiverScoreSection {...score} /></div>
            </section>
          )}
          {section === 'photo' && user && <section aria-label={t('settings.photo')}>
            <h2 className="pref-pane-title">{t('settings.photo')}</h2>
            <AvatarManager member={user} onChange={async () => { await refresh() }} />
          </section>}
          {section === 'score' && <DiverScoreSection {...score} />}
          {section === 'language' && <LanguageSection />}
          {section === 'activity' && <ActivitySection />}

          {section === 'notifications' && (
            <section aria-label={t('account.notificationsAria')} className="pref-group">
              <h2 className="pref-pane-title">{t('account.notifications')}</h2>
              <p className="ws-lede">{t('account.notificationsStored')}</p>
              {serverNotifs.error && (
                <p role="alert" className="ws-notice is-error">
                  {serverNotifs.error}
                  {!serverNotifs.loaded && <button type="button" onClick={serverNotifs.retry}>{t('common.retry')}</button>}
                </p>
              )}
              <section aria-labelledby="notif-app" aria-busy={!serverNotifs.loaded && !serverNotifs.error}>
                <h3 id="notif-app" className="pref-subhead">{t('account.notifInApp')}</h3>
                <p className="pref-subnote">{t('account.notifInAppDesc')}</p>
                {!serverNotifs.loaded && !serverNotifs.error && <span role="status" className="sr-only">{t('common.loading')}</span>}
                {serverNotifRows.map(notifRow)}
              </section>
              {calendarNotifRows.length > 0 && (
                <section aria-labelledby="notif-calendar">
                  <h3 id="notif-calendar" className="pref-subhead">{t('account.notifCalendarHeading')}</h3>
                  <p className="pref-subnote">{t('account.notifCalendarDesc')}</p>
                  {calendarNotifRows.map(notifRow)}
                </section>
              )}
              <section aria-labelledby="notif-email">
                <h3 id="notif-email" className="pref-subhead">{t('account.notifEmailHeading')}</h3>
                <EmailToggle />
                {user?.features?.shared_sessions && <EmailToggle session />}
              </section>
              <section aria-labelledby="notif-device">
                <h3 id="notif-device" className="pref-subhead">{t('account.notifOnDevice')}</h3>
                <PushOptInSection />
              </section>
            </section>
          )}

          {section === 'forYou' && <ForYouSettings key={user?.user_id} Toggle={Toggle} />}

          {section === 'photos' && <PhotosAutosaveSettings key={user?.user_id} Toggle={Toggle} />}

          {section === 'fediverse' && (
            <section aria-label={t('account.fediverse.section')} className="pref-group">
              <h2 className="pref-pane-title">{t('account.fediverse.heading')}</h2>
              <div className="pref-row">
                <div>
                  <b>{t('account.fediverse.switch')}</b>
                  <small>
                    {fediverse.loaded
                      ? fediverse.enabled
                        ? t('account.fediverse.statusOn')
                        : t('account.fediverse.statusOff')
                      : fediverse.error ? '—' : t('common.loading')}
                  </small>
                </div>
                <Toggle
                  checked={fediverse.enabled}
                  onChange={() => void fediverse.setEnabled(!fediverse.enabled)}
                  label={t('account.fediverse.switch')}
                  disabled={!fediverse.loaded}
                  busy={fediverse.busy}
                />
              </div>
              {fediverse.error && (
                <p role="alert" className="ws-notice is-error">
                  {fediverse.error}
                  {!fediverse.loaded && <button type="button" onClick={fediverse.retry}>{t('common.retry')}</button>}
                </p>
              )}

              <p className="ws-lede pref-after">{t('account.fediverse.description')}</p>
              <ol className="pref-steps" aria-label={t('account.fediverse.noteAria')}>
                <li>{t('account.fediverse.step1')}</li>
                <li>{t('account.fediverse.step2')}</li>
                <li>{t('account.fediverse.step3')}</li>
              </ol>
            </section>
          )}

          {section === 'security' && (
            <section aria-label={t('account.securityAria')}>
              <div className="pref-group">
                <h2 className="pref-pane-title">{t('account.security')}</h2>
                <h3 className="pref-subtitle">{t('account.changePassword')}</h3>
                {/* data-bwignore: documented Bitwarden extension exclusion —
                    this is an account-maintenance form, not a sign-in, so it
                    must not read as a login (no autofill/capture where the
                    user honors the attribute). */}
                <form onSubmit={changePassword} className="ws-form pref-form">
                  <label>{t('account.currentPassword')}
                    <input id="account-current-password" type="password" value={currentPassword} onChange={e => setCurrentPassword(e.target.value)}
                      autoComplete="current-password" data-bwignore="true" required />
                  </label>
                  <label><span>{t('account.newPassword')} <small>{t('account.newPasswordHint')}</small></span>
                    <input id="account-new-password" type="password" value={newPassword} onChange={e => setNewPassword(e.target.value)}
                      autoComplete="new-password" data-bwignore="true" minLength={10} required />
                  </label>
                  <label>{t('account.confirmNewPassword')}
                    <input id="account-confirm-password" type="password" value={confirm} onChange={e => setConfirm(e.target.value)}
                      autoComplete="new-password" data-bwignore="true" required />
                  </label>
                  {message?.kind === 'error' && <p role="alert" className="ws-notice is-error">{message.text}</p>}
                  <Toast message={message?.kind === 'ok' ? message.text : ''} onDone={() => setMessage(null)} />
                  <button type="submit" disabled={busy} className="ws-btn is-primary">
                    {busy ? t('account.changing') : t('account.changePassword')}
                  </button>
                </form>
              </div>

            </section>
          )}
        </div>
      </div>
      {confirmSignOut && <ConfirmDialog title={t('account.signOutConfirm')} confirmLabel={t('account.signOut')} danger busy={signingOut}
        onCancel={() => setConfirmSignOut(false)} onConfirm={() => void logout()} />}
    </div>
  )
}
