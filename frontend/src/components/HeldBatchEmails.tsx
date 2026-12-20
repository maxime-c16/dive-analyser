import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import i18n from '../i18n'
import { Clock, RefreshCw, Send, UserPlus, X } from 'lucide-react'
import ConfirmDialog from './workspace/ConfirmDialog'
import Toast from './workspace/Toast'
import SkeletonRows from './workspace/SkeletonRows'
import {
  discardHeldEmails,
  listDiversWithoutAccount,
  listHeldEmails,
  listScheduledEmails,
  releaseHeldEmails,
  unscheduleEmails,
  type DiverWithoutAccount,
  type HeldEmailGroup,
  type ScheduledEmailGroup,
} from '../services/depositsApi'

/** Server times are UTC without a zone. */
const utc = (value?: string | null) => value ? new Date(`${value}Z`) : null
const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString()

/** "00:24" today, "19 déc. 00:24" otherwise. */
function since(value?: string | null) {
  const date = utc(value)
  if (!date) return '—'
  const time = date.toLocaleTimeString(i18n.language, { hour: '2-digit', minute: '2-digit' })
  return sameDay(date, new Date()) ? time : `${date.toLocaleDateString(i18n.language, { day: 'numeric', month: 'short' })} ${time}`
}

/** The next 8:00 in the admin's own time zone: the "tomorrow morning" send. */
export function nextMorning(now = new Date()) {
  const morning = new Date(now)
  morning.setHours(8, 0, 0, 0)
  if (morning <= now) morning.setDate(morning.getDate() + 1)
  return morning
}

/** "dimanche à 08:00" */
function when(date: Date | null, t: (key: string, options?: Record<string, unknown>) => string) {
  if (!date) return '—'
  return t('admin.emails.at', {
    day: date.toLocaleDateString(i18n.language, { weekday: 'long' }),
    time: date.toLocaleTimeString(i18n.language, { hour: '2-digit', minute: '2-digit' }),
  })
}

type Asking = { kind: 'release' | 'discard'; targets: HeldEmailGroup[]; one: boolean; waiting: number }
const key = (group: { diver_id: number; user_id: number }) => `${group.diver_id}:${group.user_id}`

/**
 * Administration > Emails. Auto-ingested clips park a "pick up your dives"
 * email here: nothing reaches a friend until an admin confirms. Each session
 * queues its own row, but the sender mails each diver once for all their
 * sessions, so the list shows one row per diver and recipient.
 * Send goes out now (the cron sends within ~15 minutes) or at the next 8:00;
 * a scheduled email can be taken back until then. Skip drops it for good.
 * Divers of the session without an account are named below: no email can
 * reach them until they have one.
 */
export default function HeldBatchEmails({ onCount }: { onCount?: (waiting: number) => void } = {}) {
  const { t } = useTranslation()
  const h = (name: string, options?: Record<string, unknown>) => t(`admin.emails.${name}`, options)
  // What a confirmation covers is fixed when it opens: the rows on screen then.
  const [asking, setAsking] = useState<Asking | null>(null)
  const [later, setLater] = useState(false)
  // The queue could not be read again after an action: what is listed may be out of date.
  const [stale, setStale] = useState(false)
  const [loading, setLoading] = useState(false)
  const [askError, setAskError] = useState(false)
  const [groups, setGroups] = useState<HeldEmailGroup[] | null>(null)
  const [scheduled, setScheduled] = useState<ScheduledEmailGroup[]>([])
  const [noAccount, setNoAccount] = useState<DiverWithoutAccount[]>([])
  const [scheduledTotal, setScheduledTotal] = useState(0)
  const [noAccountTotal, setNoAccountTotal] = useState(0)
  const [total, setTotal] = useState(0)
  const [nextOffset, setNextOffset] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const ask = (kind: 'release' | 'discard', targets: HeldEmailGroup[], one = false) => {
    setAskError(false)
    setLater(false)
    setAsking({ kind, targets, one, waiting: total })
  }
  // Fixed while the sheet is open, so the label and what is sent agree.
  const morning = useMemo(() => nextMorning(), [asking])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const page = await listHeldEmails()
      setGroups(page.groups)
      setScheduled(page.scheduled)
      setScheduledTotal(page.scheduledTotal)
      setNoAccount(page.noAccount)
      setNoAccountTotal(page.noAccountTotal)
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

  // The side lists come one page at a time; their totals say what is left.
  async function moreOf(list: 'scheduled' | 'noAccount') {
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      if (list === 'scheduled') {
        const page = await listScheduledEmails(scheduled.length)
        setScheduled(current => [...current, ...page.items])
        setScheduledTotal(page.total)
      } else {
        const page = await listDiversWithoutAccount(noAccount.length)
        setNoAccount(current => [...current, ...page.items])
        setNoAccountTotal(page.total)
      }
    } catch {
      setError(t('admin.emails.loadError'))
    } finally {
      setBusy(false)
    }
  }

  async function act() {
    if (!asking) return
    const { kind, targets } = asking
    const sendAt = kind === 'release' && later ? morning : undefined
    setBusy(true)
    setNotice(null)
    setAskError(false)
    try {
      await (kind === 'release' ? releaseHeldEmails(targets, sendAt) : discardHeldEmails(targets))
      setNotice(kind === 'discard'
        ? h('skipped', { count: targets.length })
        : sendAt ? h('scheduledDone', { count: targets.length, when: when(sendAt, t) }) : h('released', { count: targets.length }))
      setAsking(null)
      // What was just handled leaves the list at once, whether or not the queue can be read again.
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

  async function takeBack(group: ScheduledEmailGroup) {
    setBusy(true)
    setNotice(null)
    setError(null)
    try {
      await unscheduleEmails([group])
      setScheduled(current => current.filter(item => key(item) !== key(group)))
      setScheduledTotal(current => Math.max(0, current - 1))
      setNotice(h('unscheduled', { name: name(group) }))
      if (!await load()) setStale(true)
    } catch {
      setError(h('actionError'))
    } finally {
      setBusy(false)
    }
  }

  const name = (group: { diver_name: string | null }) => group.diver_name ?? h('unknownDiver')
  // "À Sara" says nothing when Sara is the diver; another recipient (a parent) is named.
  const recipient = (group: HeldEmailGroup | ScheduledEmailGroup) => {
    const other = group.recipient_name && group.recipient_name.toLowerCase() !== (group.diver_name ?? '').toLowerCase()
    return other ? `${group.recipient_name} · ${group.recipient_email ?? '—'}` : group.recipient_email ?? '—'
  }
  const counts = (group: HeldEmailGroup | ScheduledEmailGroup) =>
    [h('clips', { count: group.clips }), group.sessions > 1 ? h('sessions', { count: group.sessions }) : null].filter(Boolean).join(' · ')
  const more = nextOffset !== null
  const disabled = busy || stale

  return (
    <section aria-label={h('title')} className="admin-block held-emails">
      <div className="admin-head is-repeat">
        <div><h2>{h('title')}</h2><p className="ws-lede">{h('hint')}</p></div>
        <button type="button" className="ws-btn is-icon" disabled={busy || loading} aria-label={t('admin.refresh')} title={t('admin.refresh')} onClick={() => void load()}>
          <RefreshCw size={17} className={loading ? 'animate-spin' : ''} aria-hidden />
        </button>
      </div>

      {error && <p role="alert" className="ws-notice is-error">{error} <button type="button" onClick={() => void load()}>{t('common.retry')}</button></p>}
      <Toast message={notice ?? ''} onDone={() => setNotice(null)} />
      {groups === null && !error && <SkeletonRows count={3} height={64} avatar={0} />}
      {groups && groups.length === 0 && <p className="ws-empty">{h('empty')}</p>}

      {groups && groups.length > 0 && <>
        <button type="button" className="ws-btn is-primary is-wide held-send-all" disabled={disabled} onClick={() => ask('release', groups)}>
          <Send size={16} aria-hidden />{h(more ? 'sendShown' : 'sendAll', { count: groups.length })}
        </button>
        {more && <p className="ws-lede">{h('shownOf', { shown: groups.length, count: total })}</p>}
        <ul className="admin-list held-list">
          {groups.map((group) => (
            <li key={key(group)} className="held-row">
              <div>
                <strong>{name(group)}</strong>
                <small>{counts(group)} · {h('since', { time: since(group.queued_at) })}</small>
                <small className="held-to">{recipient(group)}</small>
              </div>
              <button type="button" className="ws-btn" disabled={disabled} aria-label={h('sendFor', { name: name(group) })} onClick={() => ask('release', [group], true)}>{h('send')}</button>
              <button type="button" className="ws-btn is-icon is-danger" disabled={disabled} aria-label={h('skipFor', { name: name(group) })} title={h('skip')} onClick={() => ask('discard', [group], true)}>
                <X size={18} aria-hidden />
              </button>
            </li>
          ))}
        </ul>
        {more && (
          <button type="button" className="ws-btn is-wide" disabled={busy || loading || stale} onClick={() => void loadMore()}>{h('more', { count: total - groups.length })}</button>
        )}
        <button type="button" className="ws-link held-skip-all" disabled={disabled} onClick={() => ask('discard', groups)}>{h(more ? 'skipShown' : 'skipAll', { count: groups.length })}</button>
      </>}

      {scheduled.length > 0 && <div className="held-section">
        <h3>{h('scheduledTitle')} <span>{scheduledTotal}</span></h3>
        <ul className="admin-list held-list">
          {scheduled.map((group) => (
            <li key={key(group)} className="held-row is-scheduled">
              <div>
                <strong>{name(group)}</strong>
                <small><Clock size={13} aria-hidden className="mr-1 inline" />{h('leaves', { when: when(utc(group.send_at), t) })} · {counts(group)}</small>
                <small className="held-to">{recipient(group)}</small>
              </div>
              <button type="button" className="ws-btn" disabled={disabled} aria-label={h('unscheduleFor', { name: name(group) })} onClick={() => void takeBack(group)}>{h('unschedule')}</button>
            </li>
          ))}
        </ul>
        {scheduledTotal > scheduled.length && <button type="button" className="ws-btn is-wide" disabled={busy || loading} onClick={() => void moreOf('scheduled')}>{h('more', { count: scheduledTotal - scheduled.length })}</button>}
      </div>}

      {noAccount.length > 0 && <div className="held-section">
        <h3>{h('noAccountTitle')} <span>{noAccountTotal}</span></h3>
        <p className="ws-lede">{h('noAccountHint')}</p>
        <ul className="admin-list held-list">
          {noAccount.map((diver) => (
            <li key={diver.diver_id} className="held-row">
              <div>
                <strong>{name(diver)}</strong>
                <small>{h('clips', { count: diver.clips })}{diver.invited ? ` · ${h('invited')}` : ''}</small>
              </div>
              <Link className="ws-btn" to="/admin?tab=invites" aria-label={h('inviteFor', { name: name(diver) })}><UserPlus size={16} aria-hidden />{h('invite')}</Link>
            </li>
          ))}
        </ul>
        {noAccountTotal > noAccount.length && <button type="button" className="ws-btn is-wide" disabled={busy || loading} onClick={() => void moreOf('noAccount')}>{h('more', { count: noAccountTotal - noAccount.length })}</button>}
      </div>}

      {asking && <ConfirmDialog danger={asking.kind === 'discard'} busy={busy} onCancel={() => setAsking(null)} onConfirm={() => void act()}
        title={asking.one
          ? h(asking.kind === 'release' ? 'sendOneTitle' : 'skipOneTitle', { name: name(asking.targets[0]) })
          : h(asking.kind === 'release' ? 'sendAllTitle' : 'skipAllTitle', { count: asking.targets.length })}
        confirmLabel={asking.kind === 'release'
          ? later ? h('schedule') : h('sendNow')
          : asking.one ? h('skip') : h(asking.waiting > asking.targets.length ? 'skipShown' : 'skipAll', { count: asking.targets.length })}>
        <p>{asking.one
          ? asking.kind === 'release' ? h('sendOneBody', { name: asking.targets[0].recipient_name ?? '—', email: asking.targets[0].recipient_email ?? '—' }) : h('skipOneBody')
          : h(asking.kind === 'release' ? 'sendAllBody' : 'skipAllBody')}</p>
        {asking.kind === 'release' && <div className="ws-chips is-wrap held-when" role="radiogroup" aria-label={h('whenLabel')}>
          <button type="button" role="radio" className="ws-chip" aria-checked={!later} onClick={() => setLater(false)}>{h('now')}</button>
          <button type="button" role="radio" className="ws-chip" aria-checked={later} onClick={() => setLater(true)}>{when(morning, t)}</button>
        </div>}
        {!asking.one && asking.waiting > asking.targets.length && <p>{h('shownOf', { shown: asking.targets.length, count: asking.waiting })}</p>}
        {askError && <p role="alert" className="ws-notice is-error">{h('actionError')}</p>}
      </ConfirmDialog>}
    </section>
  )
}
