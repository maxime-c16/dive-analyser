import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react'
import { NavLink } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Bell } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import {
  listNotifications,
  markAllNotificationsRead,
  markNotificationRead,
  normalizeNotificationList,
  type AppNotification,
  type NotificationList,
} from '../services/notificationsApi'
import { takeBootstrapSeed } from '../services/bootstrap'

export type NotificationsError = 'load' | 'update' | null

type NotificationsContextValue = {
  items: AppNotification[]
  unreadCount: number
  loading: boolean
  error: NotificationsError
  /** Bumps on every successful provider load (initial, 3m poll, focus). */
  refreshTick: number
  refresh: () => void
  markRead: (id: number) => Promise<void>
  markAllRead: () => Promise<void>
  /** True once a real server count has arrived. `unreadCount` starts at 0,
   * so UI that can distinguish loading must not announce a zero. */
  countsKnown: boolean
  /** The newest 50 rows are only the first page: the server said at least
   * one further page exists (keyset continuation on /notifications). */
  pageHasMore: boolean
}

const NotificationsContext = createContext<NotificationsContextValue>({
  items: [],
  unreadCount: 0,
  loading: false,
  error: null,
  refreshTick: 0,
  refresh: () => {},
  markRead: async () => {},
  markAllRead: async () => {},
  countsKnown: false,
  pageHasMore: false,
})

export function useNotifications(): NotificationsContextValue {
  return useContext(NotificationsContext)
}

function videoPlaying(): boolean {
  try {
    return Array.from(document.querySelectorAll('video')).some(video => !video.paused)
  } catch {
    return false
  }
}

/**
 * Shared inbox state: one 3m poll (plus focus/visibility refreshes) feeds both
 * the nav badge and the /notifications page. Badge-only by design — no toast
 * per notification, so video playback is never interrupted; the scheduled poll
 * simply skips a tick while a clip is playing (same convention as WhatsNew).
 */
export function NotificationsProvider({ children }: { children: React.ReactNode }) {
  const { user } = useAuth()
  // Account changes remount the polling boundary, like WhatsNewProvider.
  return user ? (
    <AccountNotifications key={user.user_id} userId={user.user_id}>{children}</AccountNotifications>
  ) : (
    <>{children}</>
  )
}

function AccountNotifications({ userId, children }: { userId: number; children: React.ReactNode }) {
  const [items, setItems] = useState<AppNotification[]>([])
  const [unreadCount, setUnreadCount] = useState(0)
  const [countsKnown, setCountsKnown] = useState(false)
  const [pageHasMore, setPageHasMore] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<NotificationsError>(null)
  const [refreshTick, setRefreshTick] = useState(0)
  const stateRef = useRef({ items, unreadCount })
  stateRef.current = { items, unreadCount }

  const apply = useCallback((data: NotificationList) => {
    setItems(data.items)
    setUnreadCount(data.unread_count)
    setCountsKnown(true)
    setPageHasMore(data.has_more)
    setError(null)
    setRefreshTick(tick => tick + 1)
  }, [])

  const load = useCallback(async () => {
    if (typeof document !== 'undefined') {
      if (document.visibilityState === 'hidden') return
      if (videoPlaying()) return
    }
    try {
      apply(await listNotifications({ limit: 50 }))
    } catch {
      // The badge stays quiet on failure: last known count remains, the
      // /notifications page surfaces the error with a retry.
      if (stateRef.current.items.length === 0) setError('load')
    } finally {
      setLoading(false)
    }
  }, [apply])

  useEffect(() => {
    let cancelled = false
    const seeded = takeBootstrapSeed<Partial<NotificationList>>('notifications', userId)
    if (seeded) {
      apply(normalizeNotificationList(seeded))
      setLoading(false)
    } else {
      void load().finally(() => {
        if (cancelled) setLoading(false)
      })
    }
    const refresh = () => {
      void load()
    }
    const timer = window.setInterval(refresh, 180_000)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      cancelled = true
      window.clearInterval(timer)
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [load, apply, userId])

  const refresh = useCallback(() => {
    setLoading(true)
    void load()
  }, [load])

  const markRead = useCallback(async (id: number) => {
    const previous = stateRef.current
    setItems(items => items.map(item => (item.id === id ? { ...item, read_at: new Date().toISOString() } : item)))
    setUnreadCount(count => Math.max(0, count - (previous.items.find(item => item.id === id && !item.read_at) ? 1 : 0)))
    try {
      const updated = await markNotificationRead(id)
      setItems(items => items.map(item => (item.id === id ? updated : item)))
      const data = await listNotifications({ limit: 50 })
      setItems(data.items)
      setUnreadCount(data.unread_count)
      setPageHasMore(data.has_more)
      setError(null)
    } catch {
      setItems(previous.items)
      setUnreadCount(previous.unreadCount)
      setError('update')
      throw new Error('mark-read-failed')
    }
  }, [])

  const markAllRead = useCallback(async () => {
    const previous = stateRef.current
    const now = new Date().toISOString()
    setItems(items => items.map(item => (item.read_at ? item : { ...item, read_at: now })))
    setUnreadCount(0)
    try {
      await markAllNotificationsRead()
      setError(null)
    } catch {
      setItems(previous.items)
      setUnreadCount(previous.unreadCount)
      setError('update')
      throw new Error('mark-all-read-failed')
    }
  }, [])

  const value: NotificationsContextValue = {
    items,
    unreadCount,
    loading,
    error,
    refreshTick,
    refresh,
    markRead,
    markAllRead,
    countsKnown,
    pageHasMore,
  }
  return <NotificationsContext.Provider value={value}>{children}</NotificationsContext.Provider>
}

/**
 * Bell + unread badge. Same visual language as WhatsNewButton (bordered
 * chip, accent icon) but a navigation link: it opens /notifications.
 */
export function NotificationsButton({ compact = false }: { compact?: boolean }) {
  const { unreadCount } = useNotifications()
  const { t } = useTranslation()
  const label =
    unreadCount > 0
      ? t('notifications.openAriaUnread', { count: unreadCount })
      : t('notifications.openAria')
  const display = unreadCount > 99 ? '99+' : String(unreadCount)
  return (
    <NavLink
      data-testid="notifications-button"
      to="/notifications"
      aria-label={label}
      className={({ isActive }) =>
        `flex min-h-11 items-center gap-2.5 rounded-lg px-2.5 text-sm font-medium transition-colors lg:min-h-10 ${
          isActive
            ? 'bg-app-panel-elevated font-semibold text-app-text'
            : 'text-app-muted hover:bg-[var(--app-hover)] hover:text-app-text'
        } ${compact ? '' : 'w-full text-left'}`
      }
    >
      <Bell className="h-4 w-4 shrink-0" aria-hidden />
      <span className={compact ? 'hidden sm:inline' : ''}>{t('notifications.title')}</span>
      {unreadCount > 0 && (
        <span
          data-testid="notifications-badge"
          aria-hidden="true"
          className="ml-auto inline-flex min-h-5 min-w-5 items-center justify-center rounded-full bg-app-accent px-1.5 text-xs font-bold tabular-nums text-[#041d18]"
        >
          {display}
        </span>
      )}
    </NavLink>
  )
}
