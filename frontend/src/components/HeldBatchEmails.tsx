import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import i18n from '../i18n'
import { RefreshCw, Send } from 'lucide-react'
import ConfirmDialog from './workspace/ConfirmDialog'
import Toast from './workspace/Toast'
import SkeletonRows from './workspace/SkeletonRows'
import {
  discardHeldEmails,
  listHeldEmails,
  releaseHeldEmails,
  type HeldEmailGroup,
} from '../services/depositsApi'

function stamp(value?: string | null) {
  return value ? new Date(`${value}Z`).toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' }) : '—'
}

/**
 * Administration > Emails. Auto-ingested clips park a "pick up your dives"
 * email here: nothing reaches a friend until an admin confirms. Each session
 * queues its own row, but the sender mails each diver once for all their
 * sessions, so the list shows one card per diver and recipient.
 * Release schedules the email (the cron sends within ~15 minutes); Skip
 * drops it for good. Friends can still opt out in their profile.
 */
export default function HeldBatchEmails({ onCount }: { onCount?: (waiting: number) => void } = {}) {
  const { t } = useTranslation()
  const h = (key: string, options?: Record<string, unknown>) => t(`admin.emails.${key}`, options)
  // What a confirmation covers is fixed when it opens: the rows on screen then.
  const [asking, setAsking] = useState<{ kind: 'release' | 'discard'; targets: HeldEmailGroup[]; one: boolean; waiting: number } | null>(null)
  // The queue could not be read again after an action: what is listed may be out of date.
  const [stale, setStale] = useState(false)
  const [loading, setLoading] = useState(false)
  const [askError, setAskError] = useState(false)
  const ask = (kind: 'release' | 'discard', targets: HeldEmailGroup[], one = false) => { setAskError(false); setAsking({ kind, targets, one, waiting: total }) }
  const [groups, setGroups] = useState<HeldEmailGroup[] | null>(null)
  const [total, setTotal] = useState(0)
  const [nextOffset, setNextOffset] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const page = await listHeldEmails()
      setGroups(page.groups)
      setTotal(page.total)
      setNextOffset(page.nextOffset)
      setError(null)
      setStale(false)
      return true
    } catch {
      setError(t('admin.emails.loadError'))
      return false
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    void load()
  }, [load])
  // The section's badge follows what is left here.
  useEffect(() => { if (groups) onCount?.(total) }, [groups, total, onCount])

  async function loadMore() {
    if (nextOffset === null || stale || loading) return
    setBusy(true)
    try {
      setError(null)
      const page = await listHeldEmails(nextOffset)
      setGroups((current) => [...(current ?? []), ...page.groups])
      setTotal(page.total)
      setNextOffset(page.nextOffset)
    } catch {
      setError(t('admin.emails.loadError'))
    } finally {
      setBusy(false)
    }
  }

  async function act() {
    if (!asking) return
    const { kind, targets } = asking
    setBusy(true)
    setNotice(null)
    setAskError(false)
    try {
      await (kind === 'release' ? releaseHeldEmails(targets) : discardHeldEmails(targets))
      setNotice(t(kind === 'release' ? 'admin.emails.released' : 'admin.emails.skipped', { count: targets.length }))
      setAsking(null)
      // What was just handled leaves the list at once, whether or not the queue can be read again.
      const key = (group: HeldEmailGroup) => `${group.diver_id}:${group.user_id}`
      const handled = new Set(targets.map(key))
      setGroups(current => current?.filter(group => !handled.has(key(group))) ?? current)
      setTotal(current => Math.max(0, current - targets.length))
      // The old page offset belongs to the old queue: paging comes back with the fresh first page.
      setNextOffset(null)
      if (!await load()) setStale(true)
    } catch {
      // The sheet stays open with the failure, so nothing looks sent that was not.
      setAskError(true)
    } finally {
      setBusy(false)
    }
  }
  const name = (group: HeldEmailGroup) => group.diver_name ?? h('unknownDiver')
  const more = nextOffset !== null

  return (
    <section aria-label={h('title')} className="admin-block">
      <div className="admin-head is-repeat">
        <div><h2>{h('title')}</h2><p className="ws-lede">{h('hint')}</p></div>
        <button type="button" className="ws-btn is-icon" disabled={busy || loading} aria-label={t('admin.refresh')} title={t('admin.refresh')} onClick={() => void load()}>
          <RefreshCw size={17} className={loading ? 'animate-spin' : ''} aria-hidden />
        </button>
      </div>
      {groups && groups.length > 0 && <div className="admin-actions">
        <button type="button" className="ws-btn is-primary" disabled={busy || stale} onClick={() => ask('release', groups)}><Send size={16} aria-hidden />{h(more ? 'sendShown' : 'sendAll', { count: groups.length })}</button>
        <button type="button" className="ws-btn is-danger" disabled={busy || stale} onClick={() => ask('discard', groups)}>{h(more ? 'skipShown' : 'skipAll', { count: groups.length })}</button>
        {nextOffset !== null && <p className="ws-lede">{h('shownOf', { shown: groups.length, count: total })}</p>}
      </div>}

      {error && <p role="alert" className="ws-notice is-error">{error} <button type="button" onClick={() => void load()}>{t('common.retry')}</button></p>}
      <Toast message={notice ?? ''} onDone={() => setNotice(null)} />
      {groups === null && !error && <SkeletonRows count={3} height={72} avatar={0} />}
      {groups && groups.length === 0 && <p className="ws-empty">{h('empty')}</p>}
      {groups && groups.length > 0 && (
        <ul className="admin-list">
          {groups.map((group) => (
            <li key={`${group.diver_id}:${group.user_id}`} className="account-row is-actions">
              <div>
                <strong>{group.diver_name ?? h('unknownDiver')} · {h('clips', { count: group.clips })}{group.sessions > 1 && <> · {h('sessions', { count: group.sessions })}</>}</strong>
                <small>{h('to', { name: group.recipient_name ?? '—', email: group.recipient_email ?? '—' })}</small>
                <small>{h('queued', { date: stamp(group.queued_at) })}</small>
              </div>
              <button type="button" className="ws-btn is-danger" disabled={busy || stale} aria-label={h('skipFor', { name: name(group) })} onClick={() => ask('discard', [group], true)}>{h('skip')}</button>
              <button type="button" className="ws-btn" disabled={busy || stale} aria-label={h('sendFor', { name: name(group) })} onClick={() => ask('release', [group], true)}>{h('send')}</button>
            </li>
          ))}
        </ul>
      )}
      {nextOffset !== null && (
        <button type="button" className="ws-btn is-wide" disabled={busy || loading || stale} onClick={() => void loadMore()}>{h('more', { count: total - (groups?.length ?? 0) })}</button>
      )}
      {asking && <ConfirmDialog danger={asking.kind === 'discard'} busy={busy} onCancel={() => setAsking(null)} onConfirm={() => void act()}
        title={asking.one
          ? h(asking.kind === 'release' ? 'sendOneTitle' : 'skipOneTitle', { name: name(asking.targets[0]) })
          : h(asking.kind === 'release' ? 'sendAllTitle' : 'skipAllTitle', { count: asking.targets.length })}
        confirmLabel={asking.one ? h(asking.kind === 'release' ? 'send' : 'skip') : h(asking.kind === 'release' ? (asking.waiting > asking.targets.length ? 'sendShown' : 'sendAll') : (asking.waiting > asking.targets.length ? 'skipShown' : 'skipAll'), { count: asking.targets.length })}>
        <p>{asking.one
          ? asking.kind === 'release' ? h('sendOneBody', { name: asking.targets[0].recipient_name ?? '—', email: asking.targets[0].recipient_email ?? '—' }) : h('skipOneBody')
          : h(asking.kind === 'release' ? 'sendAllBody' : 'skipAllBody')}</p>
        {!asking.one && asking.waiting > asking.targets.length && <p>{h('shownOf', { shown: asking.targets.length, count: asking.waiting })}</p>}
        {askError && <p role="alert" className="ws-notice is-error">{h('actionError')}</p>}
      </ConfirmDialog>}
    </section>
  )
}
