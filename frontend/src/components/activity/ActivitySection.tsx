import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ActivityList } from './ActivityFeed'
import { getMyActivity, type ActivityItem, type ActivityPage } from '../../services/activityApi'
import SkeletonRows from '../workspace/SkeletonRows'

export type ActivityTab = 'all' | 'received' | 'sent'

const PAGE_SIZE = 30

/**
 * Personal activity history: interactions on my dives, and my own actions.
 * Cursor-paged ("load older"); switching tabs resets the feed.
 */
export function useMyActivity(tab: ActivityTab) {
  const [items, setItems] = useState<ActivityItem[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)

  const generation = useRef(0)
  useEffect(() => {
    let alive = true
    setItems([])
    setCursor(null)
    setLoaded(false)
    setBusy(true)
    setError(false)
    getMyActivity({ direction: tab, limit: PAGE_SIZE })
      .then((page: ActivityPage) => {
        if (!alive) return
        setItems(page.items)
        setCursor(page.next_before)
        setLoaded(true)
      })
      .catch(() => {
        if (alive) setError(true)
      })
      .finally(() => {
        if (alive) setBusy(false)
      })
    return () => {
      generation.current++
      alive = false
    }
  }, [tab])

  const loadOlder = () => {
    if (!cursor || busy) return
    const request = generation.current
    setError(false)
    setBusy(true)
    getMyActivity({ direction: tab, before: cursor, limit: PAGE_SIZE })
      .then(page => {
        if (request !== generation.current) return
        setItems(previous => [...previous, ...page.items])
        setCursor(page.next_before)
      })
      .catch(() => { if (request === generation.current) setError(true) })
      .finally(() => { if (request === generation.current) setBusy(false) })
  }

  return { items, loaded, busy, error, cursor, loadOlder }
}

export default function ActivitySection() {
  const { t } = useTranslation()
  const [tab, setTab] = useState<ActivityTab>('all')
  const { items, loaded, busy, error, cursor, loadOlder } = useMyActivity(tab)

  const tabs: { id: ActivityTab; labelKey: string }[] = [
    { id: 'all', labelKey: 'account.activity.tabs.all' },
    { id: 'received', labelKey: 'account.activity.tabs.received' },
    { id: 'sent', labelKey: 'account.activity.tabs.sent' },
  ]

  return (
    <section aria-label={t('account.activity.title')} className="pref-group">
      <h2 className="pref-pane-title">{t('account.sections.activity')}</h2>
      <p className="ws-lede">{t('account.activity.subtitle')}</p>

      <div className="ws-chips" role="group" aria-label={t('account.activity.tabsAria')}>
        {tabs.map(option => {
          const selected = tab === option.id
          return (
            <button
              key={option.id}
              type="button"
              aria-pressed={selected}
              onClick={() => setTab(option.id)}
              className="ws-chip"
            >
              {t(option.labelKey)}
            </button>
          )
        })}
      </div>

      {/* One short message says what happened; the rows themselves are not read out again. */}
      <p role="status" className="sr-only">{!loaded && !error ? t('account.activity.loading') : error ? '' : t('account.activity.shown', { count: items.length })}</p>
      <div className="mt-3">
        {!loaded && !error ? (
          <div aria-hidden="true"><SkeletonRows count={5} height={64} /></div>
        ) : (
          <ActivityList
            items={items}
            error={error ? t('account.activity.errorLoad') : ''}
            hasMore={!!cursor}
            loadingMore={busy}
            onLoadMore={loadOlder}
          />
        )}
      </div>
    </section>
  )
}
