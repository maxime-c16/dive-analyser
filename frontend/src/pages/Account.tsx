import { api } from "../services/api"
import MemberAvatar from '../components/MemberAvatar'
import AvatarManager from '../components/AvatarManager'
import React, { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Bell, Globe, Globe2, History, KeyRound, LogOut, ShieldCheck, UserRound } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../contexts/AuthContext'
import { runSessionMutation } from '../contexts/sessionMutex'
import { LANGUAGES, useLang } from '../i18n/I18nProvider'
import type { LanguageCode } from '../i18n/prefs'
import ActivitySection from '../components/activity/ActivitySection'
import PushOptInSection from '../components/PushOptInSection'
import { getDiverScore, type DiverScore } from '../services/activityApi'
import {
  getNotificationPrefs,
  setNotificationPref as putNotificationPref,
} from '../services/notificationsApi'
import { getBatchEmailPref, setBatchEmailPref } from '../services/depositsApi'
import { MobileShellActions } from '../navigation/mobileShellActions'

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
 * only covers API outages. Email and weekly digest stay per-device
 * local-only until a later PR ships their delivery.
 */
function useServerNotifPrefs(active: boolean, userId?: number | string): {
  prefs: Record<ServerNotifType, boolean>
  loaded: boolean
  busy: ServerNotifType | null
  error: string
  setPref: (type: ServerNotifType, next: boolean) => Promise<void>
} {
  const { t } = useTranslation()
  const cacheKey = serverPrefsCacheKey(userId)
  const [prefs, setPrefs] = useState<Record<ServerNotifType, boolean>>(() => loadServerFallback(userId))
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState<ServerNotifType | null>(null)
  const [error, setError] = useState('')
  // Account switch: drop the previous account's prefs and refetch. Without
  // this, `loaded` stays true and user B would keep seeing user A's values.
  useEffect(() => {
    setPrefs(loadServerFallback(userId))
    setLoaded(false)
    // Keyed by the resolved storage key (derived from userId).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cacheKey])
  useEffect(() => {
    if (!active || loaded) return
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
        setLoaded(true)
      })
    return () => {
      alive = false
    }
  }, [active, loaded, cacheKey, t])
  const setPref = async (type: ServerNotifType, next: boolean) => {
    const previous = prefs[type]
    setPrefs(prev => ({ ...prev, [type]: next }))
    setBusy(type)
    setError('')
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
      setError(t('account.notifSaveError'))
    } finally {
      setBusy(null)
    }
  }
  return { prefs, loaded, busy, error, setPref }
}

/**
 * Server-backed batch-email opt-out ("Récupérer mes plongeons" mail).
 * Independent from the per-device email toggle below: this one actually
 * stops the server from sending deposit-batch emails.
 */
function BatchEmailToggle() {
  const { t } = useTranslation()
  const [enabled, setEnabled] = useState(true)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    getBatchEmailPref()
      .then((value) => {
        if (live) {
          setEnabled(value)
          setLoaded(true)
        }
      })
      .catch(() => {
        if (live) setLoaded(true)
      })
    return () => {
      live = false
    }
  }, [])
  const toggle = async () => {
    setBusy(true)
    try {
      setEnabled(await setBatchEmailPref(!enabled))
    } catch {
      // Keep the previous state; the row below explains the failure path.
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <div>
        <div className="text-sm font-medium text-app-text">{t('deposits.emailToggle')}</div>
        <div className="text-xs text-app-muted">{t('deposits.emailToggleDesc')}</div>
      </div>
      <Toggle
        checked={enabled}
        onChange={() => void toggle()}
        label={t('deposits.emailToggle')}
        disabled={!loaded || busy}
      />
    </div>
  )
}

function Toggle({
  checked,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean
  onChange: () => void
  label: string
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      aria-disabled={disabled || undefined}
      onClick={onChange}
      disabled={disabled}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${
        checked ? 'border-app-accent bg-app-accent' : 'border-app bg-app-panel-elevated'
      }`}
    >
      <span
        aria-hidden
        className={`inline-block h-4 w-4 rounded-full bg-[var(--app-text)] transition-transform ${
          checked ? 'translate-x-5' : 'translate-x-1'
        }`}
      />
    </button>
  )
}

const inputCls =
  'app-input w-full text-sm'
const labelCls =
  'mb-1.5 block text-sm font-medium text-app-text'

const sections = [
  { id: 'profile', labelKey: 'account.sections.profile', icon: UserRound },
  { id: 'activity', labelKey: 'account.sections.activity', icon: History },
  { id: 'notifications', labelKey: 'account.notifications', icon: Bell },
  { id: 'fediverse', labelKey: 'account.fediverse.section', icon: Globe2 },
  { id: 'privacy', labelKey: 'account.privacy.section', icon: ShieldCheck },
  { id: 'security', labelKey: 'account.security', icon: KeyRound },
] as const

type SectionId = (typeof sections)[number]['id']

function LibrarySharingSection({ enabled, refresh }: { enabled?: boolean; refresh: () => Promise<void> }) {
  const { t } = useTranslation()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(false)

  async function toggle() {
    setSaving(true)
    setError(false)
    try {
      await api.put('/api/v1/users/me/library-sharing', { enabled: !enabled })
      await refresh()
    } catch {
      setError(true)
    } finally {
      setSaving(false)
    }
  }

  return (
    <section aria-label={t('account.privacy.section')} className="space-y-3 rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
      <h2 className="text-base font-semibold text-app-text">{t('account.privacy.section')}</h2>
      <div className="flex items-center justify-between gap-4">
        <p>{t('account.privacy.librarySharing')}</p>
        <Toggle checked={enabled === true} onChange={() => void toggle()} disabled={enabled === undefined || saving}
          label={t('account.privacy.librarySharing')} />
      </div>
      <p className="text-sm text-app-muted">{t('account.privacy.librarySharingDetails')}</p>
      {error && <p role="alert" className="text-sm text-red-400">{t('account.privacy.saveError')}</p>}
    </section>
  )
}

function LanguageSection() {
  const { t } = useTranslation()
  const { language, setLanguage } = useLang()
  return (
    <section aria-label={t('settings.language')} className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
      <h2 className="text-base font-semibold text-app-text">
        {t('settings.language')}
      </h2>
      <p className="mt-1 text-sm text-app-muted">{t('settings.languageDesc')}</p>
      <div className="mt-4 grid grid-cols-3 gap-2" role="radiogroup" aria-label={t('settings.language')}>
        {LANGUAGES.map(option => {
          const selected = language === option.value
          return (
            <label
              key={option.value}
              className={`touch-target inline-flex cursor-pointer items-center justify-center rounded-lg border px-2 py-2 text-center text-sm font-medium transition-colors focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-[var(--app-accent)] ${
                selected
                  ? 'border-app-accent bg-[var(--app-accent-soft)] text-app-accent'
                  : 'border-app bg-app-panel-elevated text-app-muted hover:border-app-strong hover:text-app-text'
              }`}
            >
              <input
                type="radio"
                name="app-language"
                value={option.value}
                checked={selected}
                onChange={() => setLanguage(option.value as LanguageCode)}
                className="sr-only"
              />
              {option.labelKey ? t(option.labelKey) : option.label}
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
function DiverScoreSection() {
  const { t, i18n } = useTranslation()
  const [score, setScore] = useState<DiverScore | null>(null)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    let alive = true
    // Deferred so a missing fetch (or any sync throw) becomes a rejection.
    Promise.resolve()
      .then(() => getDiverScore())
      .then(data => {
        if (!alive) return
        if (typeof data?.score === 'number') setScore(data)
        setLoaded(true)
      })
      .catch(() => {
        if (alive) setLoaded(true)
      })
    return () => {
      alive = false
    }
  }, [])
  if (!loaded || !score) return null
  const rows = [
    {
      label: t('account.diverScore.performance', {
        mean: score.performance.mean_score !== null ? score.performance.mean_score.toLocaleString(i18n.language, { minimumFractionDigits:1, maximumFractionDigits:1 }) : '—',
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
    <section aria-label={t('account.diverScore.title')} className="mt-6 border-t border-app pt-5">
      <div className="flex items-baseline justify-between gap-3">
        <div className="flex items-baseline gap-2.5">
          <h2 className="text-sm font-semibold text-app-text">{t('account.diverScore.title')}</h2>
          {score.provisional && (
            <span className="text-xs font-medium text-app-accent">
              {t('account.diverScore.provisional')}
            </span>
          )}
        </div>
        <p className="text-2xl font-semibold tabular-nums text-app-accent" aria-live="polite">
          {score.score.toLocaleString(i18n.language)}
          <span className="text-sm font-normal text-app-muted"> / 100</span>
        </p>
      </div>
      <p className="mt-1 text-sm text-app-muted">{t('account.diverScore.subtitle')}</p>
      <ul className="mt-4 space-y-3">
        {rows.map(row => (
          <li key={row.label}>
            <div className="flex items-baseline justify-between gap-4 text-sm">
              <span className="text-app-text">{row.label}</span>
              <span className="shrink-0 text-xs tabular-nums text-app-muted">
                {row.points.toLocaleString(i18n.language)} / {row.weight.toLocaleString(i18n.language)}
              </span>
            </div>
            <div
              role="progressbar"
              aria-label={row.label}
              aria-valuenow={row.points}
              aria-valuemin={0}
              aria-valuemax={row.weight}
              className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-app-panel-elevated"
            >
              <div
                className="h-full rounded-full bg-app-accent"
                style={{ width: `${row.weight ? Math.min(100, (row.points / row.weight) * 100) : 0}%` }}
              />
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
  setEnabled: (next: boolean) => Promise<void>
} {
  const { t } = useTranslation()
  const [enabled, setEnabledState] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!active || loaded) return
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
          setLoaded(true)
        }
      })
    return () => {
      alive = false
    }
  }, [active, loaded])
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
  return { enabled, loaded, busy, error, setEnabled }
}

export default function Account() {
  const { user, signOut, refresh } = useAuth()
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [section, setSection] = useState<SectionId>('profile')

  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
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
    await signOut()
    navigate('/login', { replace: true })
  }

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
    <div className="max-w-[1440px] pb-10">
      <header className="mb-6 border-b border-app pb-4">
        <div className="flex items-center justify-between gap-3">
          <h1 className="min-w-0 flex-1 text-[30px] font-semibold leading-tight tracking-tight text-app-text sm:text-[32px]">{t('account.title')}</h1>
          {user && (
            <Link
              to={`/users/${user.user_id}`}
              className="hidden min-h-11 items-center gap-2 rounded-full border border-app bg-app-panel px-4 text-sm font-medium text-app-text transition-colors hover:border-app-strong hover:bg-app-panel-elevated sm:inline-flex"
            >
              <UserRound className="h-4 w-4 text-app-muted" aria-hidden />
              {t('community.myProfile')}
            </Link>
          )}
          <MobileShellActions />
        </div>
        <p className="mt-1 text-sm text-app-muted">
          {t('account.signedInAs')} {displayName}
        </p>
      </header>

      <div className="grid gap-5 md:grid-cols-[208px_1fr] md:gap-6">
        <nav
          aria-label={t('account.sectionsAria')}
          className="flex h-fit flex-wrap gap-1.5 md:sticky md:top-6 md:block md:space-y-0.5"
        >
          {sections.map((item: { id: SectionId; labelKey: string; icon: React.ComponentType<{ className?: string }> }) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setSection(item.id)}
              aria-current={section === item.id ? 'true' : undefined}
              className={`touch-target flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 text-[13px] font-medium transition-colors md:w-full md:gap-3 md:px-3 md:text-sm ${
                section === item.id
                  ? 'bg-app-panel-elevated font-semibold text-app-text'
                  : 'text-app-muted hover:bg-[var(--app-hover)] hover:text-app-text'
              }`}
            >
              <item.icon className="h-4 w-4 shrink-0" aria-hidden />
              {t(item.labelKey)}
            </button>
          ))}
          <div className="mt-3 hidden border-t border-app pt-3 md:block">
            <button
              type="button"
              onClick={logout}
              className="touch-target flex w-full items-center gap-3 rounded-lg px-3 text-sm font-medium text-app-muted transition-colors hover:bg-[var(--app-hover)] hover:text-app-text"
            >
              <LogOut className="h-4 w-4 shrink-0" aria-hidden />
              {t('account.signOut')}
            </button>
          </div>
        </nav>

        <div className="min-w-0 space-y-5">

          {section === 'profile' && (
            <section aria-label={t('account.profileAria')} className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
              <div className="flex items-center gap-4">
                <MemberAvatar member={user ?? { display_name: displayName }} size={56} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
                    <span className="truncate text-base font-semibold text-app-text">{displayName}</span>
                    <span className="text-xs font-medium text-app-muted">
                      {isDiver ? t('roles.Diver') : t('roles.Administrator')}
                    </span>
                  </div>
                  <div className="mt-0.5 truncate text-sm text-app-muted">{user?.email}</div>
                </div>
              </div>
              {!isDiver && (
                <p className="mt-4 text-sm leading-6 text-app-muted">
                  <a href="/admin" className="font-medium text-app-accent hover:underline">
                    {t('account.adminHintLink')}
                  </a>
                  {t('account.adminHint')}
                </p>
              )}
              <p className="mt-3 text-xs leading-5 text-app-muted">
                {t('account.editOnProfile')}
              </p>
              {user && (
                <Link to={`/users/${user.user_id}`} className="mt-1 inline-flex min-h-11 items-center text-sm font-medium text-app-accent hover:underline sm:hidden">
                  {t('community.myProfile')}
                </Link>
              )}
              {user && <AvatarManager member={user} onChange={async () => { await refresh() }} />}
              <DiverScoreSection />
            </section>
          )}

          {section === 'activity' && <ActivitySection />}

          {section === 'notifications' && (
            <section aria-label={t('account.notificationsAria')} className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
              <h2 className="text-base font-semibold text-app-text">{t('account.notifications')}</h2>
              <p className="mt-1 text-sm text-app-muted">{t('account.notificationsStored')}</p>
              <h3 className="mt-4 text-sm font-semibold text-app-text">{t('account.notifInApp')}</h3>
              <p className="mt-1 text-xs text-app-muted">{t('account.notifInAppDesc')}</p>
              {!serverNotifs.loaded && (
                <p role="status" className="mt-2 text-xs text-app-muted">
                  {t('common.loading')}
                </p>
              )}
              {serverNotifs.busy && (
                <p role="status" className="mt-2 text-xs text-app-muted">
                  {t('account.notifSaving')}
                </p>
              )}
              {serverNotifs.error && (
                <p role="alert" className="mt-2 text-sm text-red-400">
                  {serverNotifs.error}
                </p>
              )}
              <div className="mt-1 divide-y divide-[var(--app-border)]">
                {serverNotifRows.map(row => (
                  <div key={row.type} className="flex items-center justify-between gap-4 py-3">
                    <div>
                      <div className="text-sm font-medium text-app-text">{row.label}</div>
                      <div className="text-xs text-app-muted">{row.desc}</div>
                    </div>
                    <Toggle
                      checked={serverNotifs.prefs[row.type]}
                      onChange={() => void serverNotifs.setPref(row.type, !serverNotifs.prefs[row.type])}
                      label={row.label}
                      disabled={!serverNotifs.loaded || serverNotifs.busy === row.type}
                    />
                  </div>
                ))}
              </div>
              {calendarNotifRows.length > 0 && (
                <section aria-labelledby="notif-calendar-heading">
                  <h3 id="notif-calendar-heading" className="mt-4 text-sm font-semibold text-app-text">
                    {t('account.notifCalendarHeading')}
                  </h3>
                  <p className="mt-1 text-xs text-app-muted">{t('account.notifCalendarDesc')}</p>
                  <div className="mt-1 divide-y divide-[var(--app-border)]">
                    {calendarNotifRows.map(row => (
                      <div key={row.type} className="flex items-center justify-between gap-4 py-3">
                        <div>
                          <div className="text-sm font-medium text-app-text">{row.label}</div>
                          <div className="text-xs text-app-muted">{row.desc}</div>
                        </div>
                        <Toggle
                          checked={serverNotifs.prefs[row.type]}
                          onChange={() => void serverNotifs.setPref(row.type, !serverNotifs.prefs[row.type])}
                          label={row.label}
                          disabled={!serverNotifs.loaded || serverNotifs.busy === row.type}
                        />
                      </div>
                    ))}
                  </div>
                </section>
              )}
              <h3 className="mt-5 border-t border-app pt-4 text-sm font-semibold text-app-text">{t('account.notifEmailHeading')}</h3>
              <div className="mt-1 divide-y divide-[var(--app-border)]">
                <BatchEmailToggle />
                {user?.features?.shared_sessions && <SessionEmailToggle />}
              </div>
              <h3 className="mt-5 border-t border-app pt-4 text-sm font-semibold text-app-text">{t('account.notifOnDevice')}</h3>
              <PushOptInSection />
            </section>
          )}

          {section === 'fediverse' && (
            <section aria-label={t('account.fediverse.section')} className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
              <h2 className="text-base font-semibold text-app-text">{t('account.fediverse.heading')}</h2>
              <p className="mt-1 text-sm text-app-muted">
                {t('account.fediverse.description')}
              </p>

              <p
                role="note"
                aria-label={t('account.fediverse.noteAria')}
                className="mt-3 text-sm leading-6 text-app-muted"
              >
                {t('account.fediverse.noteFull')}
              </p>

              <div className="mt-3 flex items-center justify-between gap-4 py-2">
                <div className="min-w-0">
                  <div className="text-sm font-medium text-app-text">{t('account.fediverse.heading')}</div>
                  <div className="text-xs text-app-muted">
                    {fediverse.loaded
                      ? fediverse.enabled
                        ? t('account.fediverse.statusOn')
                        : t('account.fediverse.statusOff')
                      : t('common.loading')}
                  </div>
                </div>
                <Toggle
                  checked={fediverse.enabled}
                  onChange={() => void fediverse.setEnabled(!fediverse.enabled)}
                  label={t('account.fediverse.heading')}
                />
              </div>
              {fediverse.busy && (
                <p role="status" className="text-xs text-app-muted">
                  {t('account.fediverse.saving')}
                </p>
              )}
              {fediverse.error && (
                <p role="alert" className="mt-1 text-sm text-red-400">
                  {fediverse.error}
                </p>
              )}

              <ul className="mt-3 list-disc space-y-1 pl-5 text-sm leading-6 text-app-muted">
                <li>{t('account.fediverse.step1')}</li>
                <li>{t('account.fediverse.step2')}</li>
                <li>{t('account.fediverse.step3')}</li>
              </ul>
            </section>
          )}

          {section === 'privacy' && (
            <LibrarySharingSection key={user?.user_id} enabled={user?.library_sharing_enabled} refresh={refresh} />
          )}

          {section === 'security' && (
            <section aria-label={t('account.securityAria')} className="space-y-5">
              <div className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
                <h2 className="text-base font-semibold text-app-text">
                  {t('account.changePassword')}
                </h2>
                {/* data-bwignore: documented Bitwarden extension exclusion —
                    this is an account-maintenance form, not a sign-in, so it
                    must not read as a login (no autofill/capture where the
                    user honors the attribute). */}
                <form onSubmit={changePassword} className="mt-4 space-y-4">
                  <div>
                    <label className={labelCls} htmlFor="account-current-password">
                      {t('account.currentPassword')}
                    </label>
                    <input
                      id="account-current-password"
                      type="password"
                      value={currentPassword}
                      onChange={e => setCurrentPassword(e.target.value)}
                      autoComplete="current-password"
                      data-bwignore="true"
                      className={inputCls}
                      required
                    />
                  </div>
                  <div>
                    <label className={labelCls} htmlFor="account-new-password">
                      {t('account.newPassword')} <span className="font-normal text-app-muted">{t('account.newPasswordHint')}</span>
                    </label>
                    <input
                      id="account-new-password"
                      type="password"
                      value={newPassword}
                      onChange={e => setNewPassword(e.target.value)}
                      autoComplete="new-password"
                      data-bwignore="true"
                      minLength={10}
                      className={inputCls}
                      required
                    />
                  </div>
                  <div>
                    <label className={labelCls} htmlFor="account-confirm-password">
                      {t('account.confirmNewPassword')}
                    </label>
                    <input
                      id="account-confirm-password"
                      type="password"
                      value={confirm}
                      onChange={e => setConfirm(e.target.value)}
                      autoComplete="new-password"
                      data-bwignore="true"
                      className={inputCls}
                      required
                    />
                  </div>
                  {message && (
                    <p role={message.kind === 'error' ? 'alert' : 'status'} className={`text-sm ${message.kind === 'ok' ? 'text-app-accent' : 'text-red-400'}`}>
                      {message.text}
                    </p>
                  )}
                  <button
                    type="submit"
                    disabled={busy}
                    className="app-btn-primary touch-target inline-flex items-center justify-center px-5 py-2.5 text-sm disabled:opacity-60"
                  >
                    {busy ? t('account.changing') : t('account.changePassword')}
                  </button>
                </form>
              </div>

              <div className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
                <h2 className="text-base font-semibold text-app-text">{t('account.sessions')}</h2>
                <p className="mt-1 text-sm text-app-muted">{t('account.sessionsHint')}</p>
                <button
                  type="button"
                  onClick={logout}
                  className="app-btn-secondary touch-target mt-4 inline-flex items-center justify-center gap-2 px-4 py-2.5 text-sm"
                >
                  <LogOut className="h-4 w-4" aria-hidden />
                  {t('account.signOut')}
                </button>
              </div>
            </section>
          )}
          <LanguageSection />
          {section !== 'security' && (
            <div className="md:hidden">
              <button
                type="button"
                onClick={logout}
                className="app-btn-secondary touch-target inline-flex w-full items-center justify-center gap-2 px-4 py-2.5 text-sm"
              >
                <LogOut className="h-4 w-4" aria-hidden />
                {t('account.signOut')}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function SessionEmailToggle() {
  const { t } = useTranslation()
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    let alive = true
    api.get('/api/v1/session-preferences').then(r => { if (alive) setEnabled(r.data.enabled) }).catch(() => {})
    return () => { alive = false }
  }, [])
  if (enabled === null) return null
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <div className="text-sm font-medium text-app-text">{t('account.notifGroupEmails')}</div>
      <Toggle
        checked={enabled}
        disabled={saving}
        label={t('account.notifGroupEmails')}
        onChange={async () => {
          const value = !enabled
          setSaving(true)
          try {
            await api.put('/api/v1/session-preferences', { enabled: value })
            setEnabled(value)
          } finally {
            setSaving(false)
          }
        }}
      />
    </div>
  )
}
