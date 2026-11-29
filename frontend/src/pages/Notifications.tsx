import React, { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import type { LucideIcon } from 'lucide-react'
import { AlertTriangle, Bell, CalendarDays, CheckCheck, Check, Film, MessageCircle, MessageSquare, RefreshCw, Trophy, UserRound } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { useNotifications } from '../components/Notifications'
import {
  listNotifications,
  type AppNotification,
  type CalendarNotificationView,
} from '../services/notificationsApi'
import { notificationText } from '../utils/notificationText'
import PageLoading from '../components/PageLoading'
import { MobileShellActions } from '../navigation/mobileShellActions'

function typeLabel(t: (key: string, options?: Record<string, unknown>) => string, type: string): string {
  return t(`notifications.types.${type}`, { defaultValue: type })
}

/**
 * One hue per notification family so a scanned list separates content by
 * shape AND color. Every hue is already part of the app's language — the
 * accent token for its hero content, and the muted hues the app already
 * uses elsewhere (calendar.css violet #a78bfa ≈ violet-400, SessionDetail
 * amber, SyncNotifications blue/red) — nothing invented. The icon carries
 * the meaning too; color only reinforces it.
 */
type TypeStyle = { Icon: LucideIcon; chip: string; label: string }

const TYPE_CONVERSATION: TypeStyle = { Icon: MessageCircle, chip: 'bg-sky-400/10 text-sky-400', label: 'text-sky-400' }
const TYPE_CALENDAR: TypeStyle = { Icon: CalendarDays, chip: 'bg-violet-400/10 text-violet-400', label: 'text-violet-400' }

const TYPE_STYLES: Record<string, TypeStyle> = {
  new_video: { Icon: Film, chip: 'bg-app-accent-soft text-app-accent', label: 'text-app-accent' },
  video_ready: { Icon: Film, chip: 'bg-app-accent-soft text-app-accent', label: 'text-app-accent' },
  session_video: { Icon: Film, chip: 'bg-app-accent-soft text-app-accent', label: 'text-app-accent' },
  milestone: { Icon: Trophy, chip: 'bg-amber-400/10 text-amber-400', label: 'text-amber-400' },
  new_comment: TYPE_CONVERSATION,
  comment_reply: TYPE_CONVERSATION,
  direct_message: { Icon: MessageSquare, chip: 'bg-sky-400/10 text-sky-400', label: 'text-sky-400' },
  guest_activity: { Icon: UserRound, chip: 'bg-sky-400/10 text-sky-400', label: 'text-sky-400' },
  sync_error: { Icon: AlertTriangle, chip: 'bg-red-400/10 text-red-400', label: 'text-red-400' },
  calendar_invitation: TYPE_CALENDAR,
  calendar_change: TYPE_CALENDAR,
  calendar_reminder: TYPE_CALENDAR,
  calendar_group_reminder: TYPE_CALENDAR,
  calendar_follow: TYPE_CALENDAR,
}

const TYPE_FALLBACK: TypeStyle = { Icon: Bell, chip: 'bg-app-panel-elevated text-app-muted', label: 'text-app-muted' }

/** Local calendar day of an instant, as YYYY-MM-DD. The inbox reads as
 * local days (the day the user lives in), never shifted by UTC. */
function localDayKey(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${date.getFullYear()}-${month}-${day}`
}

function dayKeyOf(iso: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return localDayKey(date)
}

/** Header for a day bucket: Aujourd'hui / Hier / the localized weekday date
 * (with the year only once it is not the current one). '' renders no header
 * (rows without a usable date). */
function groupLabel(key: string, now: Date, lang: string, t: Translate): string {
  if (!key) return ''
  if (key === localDayKey(now)) return t('notifications.groupToday')
  if (key === localDayKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1))) return t('notifications.groupYesterday')
  const date = new Date(`${key}T12:00:00`)
  if (Number.isNaN(date.getTime())) return ''
  const options: Intl.DateTimeFormatOptions = { weekday: 'long', day: 'numeric', month: 'long' }
  if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric'
  return date.toLocaleDateString(lang, options)
}

function formatWhen(iso: string | null, locale: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString(locale, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

/** "Dive of <date>" when the real session date is known and differs from the
 * day the row arrived (a synced clip can lag its session by days). The dive
 * date is naive in the app's timezone, so only its naive date part renders —
 * no timezone conversion for a calendar label. */
function sessionDateLabel(item: AppNotification, lang: string): string | null {
  if (item.type !== 'new_video' || !item.dive_date || !item.created_at) return null
  const diveDay = item.dive_date.slice(0, 10)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(diveDay)) return null
  const arrivalDay = item.created_at.slice(0, 10)
  if (diveDay === arrivalDay) return null
  const parsed = new Date(`${diveDay}T12:00:00Z`)
  if (Number.isNaN(parsed.getTime())) return null
  const label = parsed.toLocaleDateString(lang, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
  return label
}

type Translate = (key: string, options?: Record<string, unknown>) => string

/** Event time in the event's own timezone. All-day occurrences are defined
 * by local dates (models/calendar.py): a date-only value stays on the UTC
 * calendar (noon keeps the date stable in any zone), while a full instant —
 * a local midnight stored as UTC, the previous UTC day — renders its date
 * in the event timezone. */
function eventWhen(iso: string | null, timeZone: string, lang: string, allDay = false): string {
  if (!iso) return ''
  const dateOnly = allDay && iso.length === 10
  const date = new Date(dateOnly ? `${iso}T12:00:00Z` : iso)
  if (Number.isNaN(date.getTime())) return ''
  try {
    return date.toLocaleString(lang, allDay
      ? { weekday: 'short', day: 'numeric', month: 'short', timeZone: dateOnly ? 'UTC' : timeZone }
      : { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone })
  } catch {
    return date.toLocaleString(lang)
  }
}

/** Plain-language lines for a calendar alert: what changed, where, when. */
function calendarLines(t: Translate, view: Extract<CalendarNotificationView, { redacted: false }>, lang: string): string[] {
  const lines: string[] = []
  const when = view.all_day
    ? eventWhen(view.start_date, view.timezone, lang, true)
    : eventWhen(view.starts_at, view.timezone, lang)
  // Who/where: the training group (group calendars only) and the venue. The
  // venue is dropped only when the delivery session's own venue change is
  // rendered — another session's venue change must not hide this session's
  // pool (each session's change names its own venue).
  const deliveryVenueChanged = view.changes.some(change =>
    change.kinds.includes('venue_changed') && change.occurrence_id === view.occurrence_id)
  const context = [view.calendar_kind === 'group' ? view.calendar_name : null, deliveryVenueChanged ? null : view.venue_name]
    .filter(Boolean).join(' · ')
  if (view.event_cancelled) lines.push(t('notifications.calendar.eventCancelled'))
  else if (view.status === 'cancelled') lines.push(t('notifications.calendar.sessionCancelled', { when }))
  for (const change of view.changes) {
    if (change.kinds.includes('time_changed') && change.old_start && change.new_start) {
      lines.push(t('notifications.calendar.moved', {
        from: eventWhen(change.old_start, view.timezone, lang, change.old_all_day === true),
        to: eventWhen(change.new_start, view.timezone, lang, change.new_all_day === true),
      }))
    }
    if (change.kinds.includes('venue_changed')) {
      // Each session carries its own new venue; the delivery session's venue
      // is only the fallback (legacy rows, event-wide synthesized items).
      const venue = change.venue ?? view.venue_name
      lines.push(venue
        ? t('notifications.calendar.venueChanged', { venue })
        : t('notifications.calendar.venueChangedNoName'))
    }
  }
  if (!view.total_exact) {
    // An inexact total is a lower bound: it can even equal the retained
    // changes, so the uncounted indicator never depends on the comparison.
    lines.push(t('notifications.calendar.moreMany'))
  } else if (view.total > view.changes.length) {
    lines.push(t('notifications.calendar.more', { count: view.total - view.changes.length }))
  }
  if (context) lines.push(context)
  if (when) lines.push(when)
  return Array.from(new Set(lines))
}

function NotificationRow({
  item,
  onMarkRead,
  busy,
}: {
  item: AppNotification
  onMarkRead: () => void
  busy: boolean
}) {
  const { t, i18n } = useTranslation()
  const unread = !item.read_at
  const lang = i18n.resolvedLanguage?.startsWith('fr') ? 'fr' : 'en'
  const calendar = item.calendar
  const calendarView = calendar && !calendar.redacted ? calendar : null
  // A partial cancellation (one session of a multi-session event cancelled,
  // the row's own session still on) is a change alert, not "Cancelled".
  const displayKind = calendarView
    ? (calendarView.kind === 'cancellation' && !calendarView.event_cancelled && calendarView.status !== 'cancelled'
        ? 'change' : calendarView.kind)
    : null
  const generated = notificationText(item, t)
  const title = calendar
    ? calendarView
      ? `${t(`notifications.calendar.${displayKind}`)} · ${calendarView.event_title}`
      : typeLabel(t, item.type)
    : generated.title
  const body = calendar
    ? calendarView
      ? calendarLines(t, calendarView, lang).join(' · ')
      : t('notifications.calendar.redacted')
    : generated.body
  // The item carries the sync moment as its own date; when the server
  // resolved the dive's real session date and it differs, state it — the
  // "Open dive" action points at that session, not the arrival day.
  const diveDate = sessionDateLabel(item, lang)
  const { Icon, chip, label } = TYPE_STYLES[item.type] ?? TYPE_FALLBACK
  return (
    // Unread rows borrow the sidebar badge's language: solid accent mark,
    // slightly raised panel, accent edge — read rows fall back to the base
    // panel. The state is never color-only: dot + edge + weight + sr-only.
    <article
      aria-label={title}
      className={`rounded-xl border border-app p-4 ${
        unread ? 'bg-app-panel-elevated border-l-2 border-l-[var(--app-accent)]' : 'bg-app-panel'
      }`}
    >
      <div className="flex items-start gap-3">
        <span
          aria-hidden
          className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${chip} ${unread ? '' : 'opacity-60'}`}
        >
          <Icon className="h-4 w-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline justify-between gap-3">
            <p className={`min-w-0 truncate text-[11px] font-semibold uppercase tracking-[0.14em] ${unread ? label : 'text-app-muted'}`}>
              {typeLabel(t, item.type)}
              {unread ? <span className="sr-only"> · {t('notifications.unreadBadge')}</span> : null}
            </p>
            {item.created_at && (
              <time dateTime={item.created_at} className="shrink-0 text-xs text-app-muted">
                {formatWhen(item.created_at, i18n.language)}
              </time>
            )}
          </div>
          <h2 className={`mt-1 flex items-start gap-2 text-base text-app-text ${unread ? 'font-semibold' : 'font-medium'}`}>
            {unread && <span aria-hidden className="mt-2 h-2 w-2 shrink-0 rounded-full bg-app-accent" />}
            <span className="min-w-0">{title}</span>
          </h2>
          {body && <p className="mt-1 text-sm leading-6 text-app-muted">{body}</p>}
          {diveDate && <p className="mt-1 text-xs text-app-muted">{t('notifications.diveDate', { date: diveDate })}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-1">
            {calendarView && calendarView.url.startsWith('/calendar') && (
              <Link
                to={calendarView.url}
                className="touch-target inline-flex items-center gap-1.5 rounded-lg px-2 text-[13px] font-medium text-app-muted hover:text-app-text"
              >
                <CalendarDays className="h-3.5 w-3.5" aria-hidden />
                {t('notifications.calendar.openEvent')}
              </Link>
            )}
            {item.conversation_id != null && <Link to={`/messages/${item.conversation_id}`} className="touch-target inline-flex items-center rounded-lg px-2 text-[13px] font-medium text-app-muted hover:text-app-text">{t('messages.open')}</Link>}
            {item.type === 'session_video' && (
              <Link
                to={item.session_id ? `/sessions/shared/${item.session_id}` : "/dives"}
                className="touch-target inline-flex items-center gap-1.5 rounded-lg px-2 text-[13px] font-medium text-app-muted hover:text-app-text"
              >
                <Film className="h-3.5 w-3.5" aria-hidden />
                {t('nav.dives')}
              </Link>
            )}
            {item.dive_id != null && (
              <Link
                to={`/dives?clip=${item.dive_id}`}
                className="touch-target inline-flex items-center gap-1.5 rounded-lg px-2 text-[13px] font-medium text-app-muted hover:text-app-text"
              >
                <Film className="h-3.5 w-3.5" aria-hidden />
                {t('notifications.openDive')}
              </Link>
            )}
            {unread && (
              <button
                type="button"
                onClick={onMarkRead}
                disabled={busy}
                className="touch-target inline-flex items-center gap-1.5 rounded-lg px-2 text-[13px] font-medium text-app-muted hover:text-app-text disabled:opacity-60"
              >
                <Check className="h-3.5 w-3.5" aria-hidden />
                {t('notifications.markRead')}
              </button>
            )}
          </div>
        </div>
      </div>
    </article>
  )
}

export default function Notifications() {
  const { user } = useAuth()
  return <AccountNotificationsPage key={user?.user_id ?? 'anonymous'} />
}

function AccountNotificationsPage() {
  const { t, i18n } = useTranslation()
  const { items, unreadCount, loading, error, refreshTick, refresh, markRead, markAllRead, countsKnown, pageHasMore } = useNotifications()
  const [unreadOnly, setUnreadOnly] = useState(false)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [busyAll, setBusyAll] = useState(false)
  const [actionError, setActionError] = useState(false)
  // Server-fetched unread page (limit 50, like the provider). The badge
  // counts every unread row, but the provider only holds the 50 newest, so
  // filtering it in memory would hide older unread rows. When the unread
  // filter is on, refetch with unread_only=true instead; until the response
  // arrives (or when it fails) fall back to the in-memory filter.
  const [serverUnread, setServerUnread] = useState<AppNotification[] | null>(null)
  const [serverUnreadHasMore, setServerUnreadHasMore] = useState(false)

  // Explicit continuation beyond the first 50 rows, per current filter.
  // Kept separate from the provider page so a 60s poll never loses rows the
  // user already paged into view; switching filters rebuilds it.
  const [older, setOlder] = useState<AppNotification[]>([])
  const [olderCursor, setOlderCursor] = useState<number | null>(null)
  const [olderHasMore, setOlderHasMore] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const pageGeneration = useRef(0)
  const pendingPage = useRef(false)

  useEffect(() => {
    if (!unreadOnly) {
      setServerUnread(null)
      return
    }    let alive = true
    void (async () => {
      try {
        const data = await listNotifications({ unreadOnly: true, limit: 50 })
        if (!alive) return
        setServerUnread(data.items)
        setServerUnreadHasMore(data.has_more)
      } catch {
        if (alive) {
          setServerUnread(null)
          setServerUnreadHasMore(false)
        }
      }
    })()
    return () => {
      alive = false
    }
    // refreshTick replays the unread_only fetch whenever the provider poll
    // (60s, focus, visibility) succeeds, so arrivals visible in the badge
    // also appear in the filtered list. Same query as the filter, so no
    // dedup needed: the provider holds the 50 newest, this holds the 50
    // newest unread.
  }, [unreadOnly, refreshTick])

  // Continuation pages below are anchored to the last row already on
  // screen, so switching filters (and therefore re-anchoring) drops them.
  useEffect(() => {
    pendingPage.current = false
    setOlder([])
    setOlderCursor(null)
    setOlderHasMore(false)
    setLoadingMore(false)
    // A filter switch moves the head anchor (the unread stream's deepest
    // row differs from the all stream's). Record the fresh anchor as the
    // baseline instead of letting the rebase see "the head jumped" — a
    // switch announces no arrival, so server truth owns the control.
    headAnchorRef.current = null
    return () => { pageGeneration.current += 1 }
  }, [unreadOnly])

  // A refresh can displace rows out of the first page while the user has
  // paged past it: the head grows (61–12 replaces 60–11) and the rows between
  // the two heads (11) become unreachable from both lists — the dedup only
  // merges rows, it cannot reach a row beyond either cursor. When the head's
  // anchor moves forward while a continuation is loaded, rebase the cursor to
  // the fresh head anchor: the next "Show older" re-fetches the displaced
  // range from the server (bounded by the same limit; rows already loaded
  // merge instead of accumulating). A shrinking/removal head never rebases,
  // and rows are never dropped — only their cursor is moved forward.
  const headBase = unreadOnly ? (serverUnread ?? items) : items
  const headAnchor = headBase[headBase.length - 1]?.id ?? null
  const headAnchorRef = useRef<number | null>(null)
  useEffect(() => {
    const previous = headAnchorRef.current
    headAnchorRef.current = headAnchor
    if (previous === null || headAnchor === null || headAnchor <= previous) return
    // The head moved forward: align the continuation boundary to the fresh
    // head's deepest row, no matter what continuation is on the wire. The
    // generation bump ends the ownership of every request launched before
    // the rebase (success/error AND finally: none of them may clear the
    // pending fence of a newer page); the fence lifts here, the control is
    // actionable immediately, and the displaced rows arrive with the next
    // request (bounded by the same page limit).
    pageGeneration.current += 1
    if (olderCursor === null || headAnchor > olderCursor) {
      setOlderCursor(headAnchor)
    }
    setOlderHasMore(true)
    pendingPage.current = false
    setLoadingMore(false)
  }, [headAnchor, olderCursor])

  const firstPage = unreadOnly
    ? (serverUnread ?? items).filter(item => !item.read_at)
    : items
  // A refresh can move a continuation row into the first page. Prefer its
  // fresh server state and render each notification exactly once.
  const visible = [...new Map([...older, ...firstPage].map(item => [item.id, item])).values()]
    .filter(item => !unreadOnly || !item.read_at)
    .sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? '') || b.id - a.id)

  // Group the visible rows under day headers (Aujourd'hui / Hier / date).
  // `visible` is newest-first, so consecutive rows sharing a local day are
  // consecutive in the list — one pass builds ordered, non-overlapping
  // buckets without re-sorting.
  const now = new Date()
  const lang = i18n.resolvedLanguage?.startsWith('fr') ? 'fr' : 'en'
  const dayGroups: Array<{ key: string; label: string; items: AppNotification[] }> = []
  for (const item of visible) {
    const key = dayKeyOf(item.created_at)
    const last = dayGroups[dayGroups.length - 1]
    if (last && last.key === key) last.items.push(item)
    else dayGroups.push({ key, label: groupLabel(key, now, lang, t), items: [item] })
  }

  // The "more" promise comes from whichever page is currently the deepest:
  // the provider/unread first fetch when nothing else has been loaded.
  const hasMore = loadingMore
    ? true
    : !unreadOnly
      ? olderCursor !== null ? olderHasMore : pageHasMore
      : serverUnread === null
        ? false
        : olderCursor !== null ? olderHasMore : serverUnreadHasMore

  const handleLoadMore = async () => {
    const base = unreadOnly ? (serverUnread ?? items) : items
    const anchor = olderCursor ?? base[base.length - 1]?.id ?? null
    if (anchor == null || pendingPage.current) return
    const generation = pageGeneration.current
    pendingPage.current = true
    setLoadingMore(true)
    setActionError(false)
    try {
      const data = await listNotifications({
        unreadOnly: unreadOnly || undefined,
        limit: 50,
        beforeId: anchor,
      })
      if (generation !== pageGeneration.current) return
      // Merge by id: a rebased cursor re-returns rows the user already
      // loaded, and the server's fresh copy must replace the stale one
      // without duplicating state.
      setOlder(previous => {
        const merged = new Map(previous.map(row => [row.id, row]))
        for (const row of data.items) merged.set(row.id, row)
        return [...merged.values()]
      })
      const next = data.items[data.items.length - 1]?.id ?? anchor
      setOlderCursor(next)
      setOlderHasMore(data.has_more)
    } catch {
      if (generation === pageGeneration.current) setActionError(true)
    } finally {
      if (generation === pageGeneration.current) {
        pendingPage.current = false
        setLoadingMore(false)
      }
    }
  }

  const handleMarkRead = async (id: number) => {
    setBusyId(id)
    setActionError(false)
    try {
      await markRead(id)
      if (unreadOnly) setServerUnread(prev => (prev ? prev.filter(item => item.id !== id) : prev))
      // The read state also applies to rows the user paged in beyond the
      // provider's first 50 (both filters keep their visible state).
      setOlder(prev => prev.map(item => (item.id === id ? { ...item, read_at: item.read_at ?? new Date().toISOString() } : item)))
    } catch {
      setActionError(true)
    } finally {
      setBusyId(null)
    }
  }

  const handleMarkAll = async () => {
    setBusyAll(true)
    setActionError(false)
    try {
      await markAllRead()
      if (unreadOnly) {
        setServerUnread([])
        setServerUnreadHasMore(false)
      }
      pageGeneration.current += 1
      pendingPage.current = false
      setLoadingMore(false)
      setOlderHasMore(false)
      setOlder(prev => prev.map(item => ({ ...item, read_at: item.read_at ?? new Date().toISOString() })))
    } catch {
      setActionError(true)
    } finally {
      setBusyAll(false)
    }
  }

  return (
    <div className="mx-auto max-w-3xl">
      <header className="mb-5 border-b border-app pb-4">
        <div className="flex items-center gap-2">
          <h1 className="flex min-w-0 flex-1 items-center gap-2 text-3xl font-semibold tracking-tight text-app-text">
            <Bell className="h-6 w-6 text-app-accent max-lg:hidden" aria-hidden />
            {t('notifications.heading')}
          </h1>
          <MobileShellActions />
        </div>
      </header>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div role="group" aria-label={t('notifications.filterAria')} className="flex gap-1 rounded-full border border-app bg-app-panel p-1">
          <button
            type="button"
            aria-pressed={!unreadOnly}
            onClick={() => setUnreadOnly(false)}
            className={`min-h-9 rounded-full px-3 text-sm font-medium ${
              !unreadOnly
                ? 'bg-app-panel-elevated text-app-text shadow-[inset_0_0_0_1px_var(--app-border-strong)]'
                : 'text-app-muted hover:text-app-text'
            }`}
          >
            {t('notifications.showAll')}
          </button>
          <button
            type="button"
            aria-pressed={unreadOnly}
            onClick={() => setUnreadOnly(true)}
            className={`min-h-9 rounded-full px-3 text-sm font-medium ${
              unreadOnly
                ? 'bg-app-panel-elevated text-app-text shadow-[inset_0_0_0_1px_var(--app-border-strong)]'
                : 'text-app-muted hover:text-app-text'
            }`}
          >
            {countsKnown
              ? t('notifications.unreadOnly', { count: unreadCount })
              : t('notifications.unreadOnlyPending')}
          </button>
        </div>
        <button
          type="button"
          onClick={handleMarkAll}
          disabled={busyAll || unreadCount === 0}
          className="touch-target ml-auto inline-flex shrink-0 items-center gap-2 whitespace-nowrap rounded-full px-2 text-sm font-medium text-app-accent disabled:text-app-muted disabled:opacity-60"
        >
          <CheckCheck className="h-4 w-4" aria-hidden />
          {busyAll ? t('notifications.saving') : t('notifications.markAllRead')}
        </button>
      </div>

      {(actionError || error === 'update') && (
        <p role="alert" className="mb-4 border border-app bg-app-panel p-3 text-sm text-red-400">
          {t('notifications.errorAction')}
        </p>
      )}

      {loading && items.length === 0 ? (
        <PageLoading message={t('notifications.loading')} />
      ) : error === 'load' && items.length === 0 ? (
        <div className="border border-app bg-app-panel p-8 text-center" role="alert">
          <p className="text-sm text-app-muted">{t('notifications.errorLoad')}</p>
          <button
            type="button"
            onClick={refresh}
            className="touch-target mt-4 inline-flex items-center gap-2 border border-app bg-app-panel-elevated px-4 py-2.5 text-sm font-medium text-app-text"
          >
            <RefreshCw className="h-4 w-4" aria-hidden />
            {t('common.retry')}
          </button>
        </div>
      ) : visible.length === 0 ? (
        <div className="border border-app bg-app-panel p-8 text-center" role="status">
          <Bell className="mx-auto h-8 w-8 text-app-muted" aria-hidden />
          <p className="mt-3 font-medium text-app-text">
            {unreadOnly ? t('notifications.emptyUnread') : t('notifications.emptyAll')}
          </p>
          <p className="mt-1 text-sm text-app-muted">{t('notifications.emptyHint')}</p>
        </div>
      ) : (
        <>
        {/* Day buckets: the list is sorted newest-first, so a bucket starts
            wherever the local calendar day changes. Rows without a usable
            date share one header-less group at the end. */}
        <div className="grid gap-6" aria-label={t('notifications.listAria')}>
          {dayGroups.map((group, index) => {
            const headingId = group.label ? `notif-day-${group.key || index}` : undefined
            return (
              <section key={group.key || `unknown-${index}`} aria-labelledby={headingId}>
                {group.label && (
                  <h3 id={headingId} className="text-[11px] font-semibold uppercase tracking-[0.14em] text-app-muted">
                    {group.label}
                  </h3>
                )}
                <div role="list" className={group.label ? 'mt-2 grid gap-3' : 'grid gap-3'}>
                  {group.items.map(item => (
                    <div key={item.id} role="listitem">
                      <NotificationRow item={item} onMarkRead={() => void handleMarkRead(item.id)} busy={busyId === item.id} />
                    </div>
                  ))}
                </div>
              </section>
            )
          })}
        </div>
        {hasMore && (
          <button
            type="button"
            onClick={() => void handleLoadMore()}
            disabled={loadingMore}
            className="touch-target mt-4 inline-flex items-center gap-2 border border-app bg-app-panel-elevated px-4 py-2.5 text-sm font-medium text-app-text disabled:opacity-60"
          >
            {loadingMore ? t('common.loading') : t('notifications.loadMore')}
          </button>
        )}
        </>
      )}
    </div>
  )
}
