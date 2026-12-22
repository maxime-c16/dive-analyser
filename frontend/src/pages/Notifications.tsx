import React, { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Bell, CalendarDays, CheckCheck, Check, Film, RefreshCw } from 'lucide-react'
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
      const fromText = eventWhen(change.old_start, view.timezone, lang, change.old_all_day === true)
      const sameDay = !change.old_all_day && !change.new_all_day &&
        eventWhen(change.old_start, view.timezone, lang, true) === eventWhen(change.new_start, view.timezone, lang, true)
      const toText = sameDay
        ? new Date(change.new_start).toLocaleTimeString(lang, { hour: '2-digit', minute: '2-digit', timeZone: view.timezone })
        : eventWhen(change.new_start, view.timezone, lang, change.new_all_day === true)
      lines.push(t('notifications.calendar.moved', { from: fromText, to: toText }))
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
  const hasTimeChange = view.changes.some(change => change.kinds.includes('time_changed') && change.old_start && change.new_start)
  if (context) lines.push(context)
  if (when && !hasTimeChange) lines.push(when)
  return Array.from(new Set(lines))
}

function NotificationRow({
  item,
  onMarkRead,
  onOpen,
  busy,
}: {
  item: AppNotification
  onMarkRead: () => void
  onOpen: () => void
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
  const generated = notificationText(item, t, i18n.language)
  const category = typeLabel(t, item.type)
  const rawTitle = calendar
    ? calendarView
      ? `${t(`notifications.calendar.${displayKind}`)} · ${calendarView.event_title}`
      : category
    : generated.title
  const title = rawTitle || category
  const showCategory = Boolean(rawTitle && rawTitle !== category)
  const body = calendar
    ? calendarView
      ? calendarView.kind === 'step'
        ? [calendarView.step_label, calendarView.step_phase === 'open' ? t('notifications.calendar.stepOpen')
          : calendarView.step_due_at && t('notifications.calendar.stepDue', {
            when: new Intl.DateTimeFormat(lang, { dateStyle: 'medium', timeStyle: 'short',
              timeZone: calendarView.timezone }).format(new Date(calendarView.step_due_at)),
          })].filter(Boolean).join(' · ')
        : calendarLines(t, calendarView, lang).join(' · ')
      : t('notifications.calendar.redacted')
    : generated.body
  // The item carries the sync moment as its own date; when the server
  // resolved the dive's real session date and it differs, state it — the
  // "Open dive" action points at that session, not the arrival day.
  const diveDate = sessionDateLabel(item, lang)
  const detectionOpensSession = item.session_id && item.detection && item.detection.outcome !== 'ready'
  return (
    <article
      aria-label={unread ? `${title} · ${t('notifications.unreadBadge')}` : title}
      className={`px-4 py-4 transition-colors sm:px-5 ${unread ? 'bg-[var(--app-hover)]' : ''}`}
    >
      <div className="flex flex-col gap-1 sm:flex-row sm:items-start sm:justify-between sm:gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-start gap-2">
            {unread && (
              <span
                className="mt-2 h-2 w-2 shrink-0 rounded-full bg-app-accent"
                aria-hidden="true"
              />
            )}
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                <h2 className="text-[15px] font-semibold leading-snug text-app-text">
                  {title}
                </h2>
                {showCategory && (
                  <span className="hidden shrink-0 text-xs text-app-muted sm:inline">· {category}</span>
                )}
              </div>
              {(showCategory || item.created_at) && (
                <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-app-muted sm:hidden">
                  {showCategory && <span>{category}</span>}
                  {showCategory && item.created_at && <span aria-hidden="true">·</span>}
                  {item.created_at && (
                    <time dateTime={item.created_at} className="tabular-nums">
                      {formatWhen(item.created_at, i18n.language)}
                    </time>
                  )}
                </div>
              )}
            </div>
          </div>
          {body && <p className="mt-1.5 text-sm leading-6 text-app-muted">{body}</p>}
          {diveDate && <p className="mt-1 text-xs text-app-muted">{t('notifications.diveDate', { date: diveDate })}</p>}
        </div>
        {item.created_at && (
          <time dateTime={item.created_at} className="hidden shrink-0 pt-0.5 text-xs tabular-nums text-app-muted sm:inline">
            {formatWhen(item.created_at, i18n.language)}
          </time>
        )}
      </div>
      <div className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1">
        {calendarView && calendarView.url.startsWith('/calendar') && (
          <Link
            onClick={onOpen}
            to={calendarView.url}
            className="inline-flex min-h-11 items-center gap-1.5 text-sm font-medium text-app-accent hover:underline sm:min-h-9"
          >
            <CalendarDays className="h-4 w-4" aria-hidden />
            {t('notifications.calendar.openEvent')}
          </Link>
        )}
        {item.conversation_id != null && (
          <Link
            onClick={onOpen}
            to={`/messages/${item.conversation_id}`}
            className="inline-flex min-h-11 items-center text-sm font-medium text-app-accent hover:underline sm:min-h-9"
          >
            {t('messages.open')}
          </Link>
        )}
        {item.type === 'session_video' && (
          <Link
            onClick={onOpen}
            to={item.session_id ? `/sessions/shared/${item.session_id}` : "/dives"}
            className="inline-flex min-h-11 items-center gap-1.5 text-sm font-medium text-app-accent hover:underline sm:min-h-9"
          >
            <Film className="h-4 w-4" aria-hidden />
            {t('nav.dives')}
          </Link>
        )}
        {item.type === 'session_detection' && (
          <Link
            onClick={onOpen}
            to={detectionOpensSession ? `/sessions/shared/${item.session_id}` : item.session_id
              // Nothing left to assign: open what DiverID sorted.
              ? `/triage?${item.detection?.count === 0 && item.detection.sorted ? 'tab=incomplete&' : ''}session=${item.session_id}` : '/triage'}
            className="inline-flex min-h-11 items-center gap-1.5 text-sm font-medium text-app-accent hover:underline sm:min-h-9"
          >
            <Film className="h-4 w-4" aria-hidden />
            {t(detectionOpensSession ? 'notifications.openSession' : 'notifications.openTriage')}
          </Link>
        )}
        {item.dive_id != null && (
          <Link
            onClick={onOpen}
            to={`/dives?clip=${item.dive_id}&scope=all`}
            className="inline-flex min-h-11 items-center gap-1.5 text-sm font-medium text-app-accent hover:underline sm:min-h-9"
          >
            <Film className="h-4 w-4" aria-hidden />
            {t('notifications.openDive')}
          </Link>
        )}
        {unread && (
          <button
            type="button"
            onClick={onMarkRead}
            disabled={busy}
            className="inline-flex min-h-11 items-center gap-1.5 text-sm text-app-muted transition-colors hover:text-app-text disabled:opacity-60 sm:min-h-9"
          >
            <Check className="h-4 w-4" aria-hidden />
            {t('notifications.markRead')}
          </button>
        )}
      </div>
    </article>
  )
}

export default function Notifications() {
  const { user } = useAuth()
  return <AccountNotificationsPage key={user?.user_id ?? 'anonymous'} />
}

function AccountNotificationsPage() {
  const { t } = useTranslation()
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
    <div className="max-w-[1440px] pb-10">
      <header className="mb-5 border-b border-app pb-4">
        <div className="flex items-center gap-2">
          <h1 className="min-w-0 flex-1 text-[30px] font-semibold leading-tight tracking-tight text-app-text sm:text-[32px]">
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
            className={`min-h-11 rounded-full px-3.5 text-sm font-medium transition-colors sm:min-h-9 ${
              !unreadOnly
                ? 'bg-app-panel-elevated text-app-text'
                : 'text-app-muted hover:text-app-text'
            }`}
          >
            {t('notifications.showAll')}
          </button>
          <button
            type="button"
            aria-pressed={unreadOnly}
            onClick={() => setUnreadOnly(true)}
            className={`min-h-11 rounded-full px-3.5 text-sm font-medium transition-colors sm:min-h-9 ${
              unreadOnly
                ? 'bg-app-panel-elevated text-app-text'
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
          className="touch-target ml-auto inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 text-sm font-medium text-app-accent transition-colors hover:bg-[var(--app-hover)] disabled:text-app-muted disabled:opacity-50"
        >
          <CheckCheck className="h-4 w-4" aria-hidden />
          {busyAll ? t('notifications.saving') : t('notifications.markAllRead')}
        </button>
      </div>

      {(actionError || error === 'update') && (
        <p role="alert" className="mb-4 rounded-xl border border-red-400/25 bg-red-500/10 p-3 text-sm text-red-300">
          {t('notifications.errorAction')}
        </p>
      )}

      {loading && items.length === 0 ? (
        <PageLoading message={t('notifications.loading')} />
      ) : error === 'load' && items.length === 0 ? (
        <div className="rounded-2xl border border-app bg-app-panel p-8 text-center" role="alert">
          <p className="text-sm text-app-muted">{t('notifications.errorLoad')}</p>
          <button
            type="button"
            onClick={refresh}
            className="app-btn-secondary touch-target mt-4 inline-flex items-center gap-2 px-4 py-2.5 text-sm"
          >
            <RefreshCw className="h-4 w-4" aria-hidden />
            {t('common.retry')}
          </button>
        </div>
      ) : visible.length === 0 ? (
        <div className="rounded-2xl border border-app bg-app-panel p-10 text-center" role="status">
          <Bell className="mx-auto h-7 w-7 text-app-muted/70" aria-hidden />
          <p className="mt-3 font-medium text-app-text">
            {unreadOnly ? t('notifications.emptyUnread') : t('notifications.emptyAll')}
          </p>
          <p className="mt-1 text-sm text-app-muted">{t('notifications.emptyHint')}</p>
        </div>
      ) : (
        <>
        <div className="divide-y divide-[var(--app-border)] overflow-hidden rounded-2xl border border-app bg-app-panel" role="list" aria-label={t('notifications.listAria')}>
          {visible.map(item => (
            <div key={item.id} role="listitem">
              <NotificationRow item={item} onMarkRead={() => void handleMarkRead(item.id)}
                onOpen={() => { if (!item.read_at) void markRead(item.id).catch(() => {}) }} busy={busyId === item.id} />
            </div>
          ))}
        </div>
        {hasMore && (
          <button
            type="button"
            onClick={() => void handleLoadMore()}
            disabled={loadingMore}
            className="app-btn-secondary touch-target mt-4 inline-flex items-center gap-2 px-4 py-2.5 text-sm disabled:opacity-60"
          >
            {loadingMore ? t('common.loading') : t('notifications.loadMore')}
          </button>
        )}
        </>
      )}
    </div>
  )
}
