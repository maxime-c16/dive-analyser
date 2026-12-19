import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import SkeletonRows from './workspace/SkeletonRows'
import ConfirmDialog from './workspace/ConfirmDialog'
import Toast from './workspace/Toast'
import { listAccountHistory, listAccountSessions, resetPassword, revokeAccountSession, revokeSessions, type AccountAuditEvent, type AccountSession, adminError } from '../services/adminUsersApi'

const EVENTS = ['user_created', 'user_updated', 'user_disabled', 'user_enabled', 'password_reset', 'password_changed', 'session_revoked', 'ownership_granted', 'ownership_revoked', 'login_rate_limited']
const FILTERS = ['user_updated', 'ownership_granted', 'ownership_revoked', 'session_revoked', 'password_reset', 'user_disabled', 'user_enabled']
type Action = { title: string; body: string; label: string; done: string; run: () => Promise<unknown> }

/** Sessions and password for one account, or its audit history. */
export default function AccountSecurity({ accountId, section, self, onRefresh }: { accountId: number; section: string; self: boolean; onRefresh: () => Promise<void> }) {
  const { t, i18n } = useTranslation()
  const history = section === 'history'
  const [sessions, setSessions] = useState<AccountSession[]>([])
  const [events, setEvents] = useState<AccountAuditEvent[]>([])
  const [total, setTotal] = useState(0)
  const [offset, setOffset] = useState(0)
  const [filter, setFilter] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [password, setPassword] = useState('')
  const [reload, setReload] = useState(0)
  const [action, setAction] = useState<Action | null>(null)
  useEffect(() => { setOffset(0); setFilter(''); setNotice(''); setPassword('') }, [accountId, section])
  useEffect(() => {
    let live = true
    setLoading(true); setError(''); setSessions([]); setEvents([])
    // A reply without its list reads as empty, never as a crash.
    const pending = history
      ? listAccountHistory(accountId, filter, offset).then(value => { if (live) { setEvents(value.events ?? []); setTotal(value.total ?? 0) } })
      : listAccountSessions(accountId, offset).then(value => { if (live) { setSessions(value.sessions ?? []); setTotal(value.total ?? 0) } })
    pending.catch(() => { if (live) setError(t(history ? 'admin.security.historyError' : 'admin.security.sessionsError')) }).finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [accountId, history, offset, filter, reload, t])
  async function runAction() {
    if (!action) return
    setBusy(true); setError(''); setNotice('')
    try {
      await action.run(); setPassword(''); setNotice(action.done); setAction(null); setReload(value => value + 1)
      await onRefresh()
    } catch (reason) { setError(adminError(reason, t)) } finally { setBusy(false) }
  }
  const stamp = (value: string | null) => value ? new Date(value).toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' }) : t('admin.notRecorded')
  const eventName = (event: AccountAuditEvent) => event.details?.new_role ? t('admin.security.event.role', { role: event.details.new_role })
    : EVENTS.includes(event.event_type) ? t(`admin.security.event.${event.event_type}`) : event.event_type.replace(/_/g, ' ')
  return <>
    <section className="account-panel">
      <h2>{t(history ? 'admin.security.historyTitle' : 'admin.security.sessionsTitle')}</h2>
      <p className="ws-lede">{t(history ? 'admin.security.historyHint' : 'admin.security.sessionsHint')}</p>
      <Toast message={notice} onDone={() => setNotice('')} />
      {error && !action && <p role="alert" className="ws-notice is-error">{error} <button type="button" onClick={() => setReload(value => value + 1)}>{t('common.retry')}</button></p>}
      {history && <label className="account-search">{t('admin.security.filter')}
        <select value={filter} onChange={event => { setFilter(event.target.value); setOffset(0) }}>
          <option value="">{t('admin.security.filterAll')}</option>
          {FILTERS.map(id => <option key={id} value={id}>{t(`admin.security.filterOption.${id}`)}</option>)}
        </select>
      </label>}
      {loading ? <SkeletonRows count={3} height={68} avatar={0} /> : history ? <div className="account-timeline">
        {events.map(event => <div key={event.event_id}>
          <strong>{eventName(event)}</strong>
          <small>{stamp(event.created_at)} · {event.actor.startsWith('admin:') ? t('admin.security.byAdmin', { id: event.actor.slice(6) }) : event.actor}</small>
          {event.diver_id !== null && <small>{t('admin.security.diver', { id: event.diver_id })}</small>}
          {event.details?.fields?.length ? <small>{t('admin.security.changed', { fields: event.details.fields.map(field => t(`admin.security.field.${field}`, { defaultValue: field.replace(/_/g, ' ') })).join(', ') })}</small> : null}
          {event.details?.revoked_sessions !== undefined && <small>{t('admin.security.signedOut', { count: event.details.revoked_sessions })}</small>}
        </div>)}
        {!events.length && !error && <p className="ws-empty">{t('admin.security.noEvents')}</p>}
      </div> : <div>
        {sessions.map(session => <div key={session.session_id} className="account-row">
          <div>
            <strong>{t('admin.security.session', { id: session.session_id })}</strong>
            <small>{t('admin.security.sessionCreated', { date: stamp(session.created_at) })}</small>
            <small>{t('admin.security.sessionUsed', { used: stamp(session.last_used_at), expires: stamp(session.expires_at) })}</small>
          </div>
          {!self && <button type="button" className="ws-btn is-danger" disabled={busy}
            onClick={() => setAction({ title: t('admin.security.signOutOneTitle', { id: session.session_id }), body: t('admin.security.signOutOneBody'), label: t('admin.security.signOut'), done: t('admin.security.signedOutOne'), run: () => revokeAccountSession(accountId, session.session_id) })}>
            {t('admin.security.signOut')}
          </button>}
        </div>)}
        {!sessions.length && !error && <p className="ws-empty">{t('admin.security.noSessions')}</p>}
        {self && <p className="account-hint">{t('admin.security.selfHint')}</p>}
      </div>}
      {!loading && total > 50 && <nav aria-label={t('admin.pages')} className="directory-pages">
        <span>{t('admin.range', { from: offset + 1, to: Math.min(offset + 50, total), total })}</span>
        <button type="button" className="ws-btn" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>{t('admin.previous')}</button>
        <button type="button" className="ws-btn" disabled={offset + 50 >= total} onClick={() => setOffset(offset + 50)}>{t('admin.next')}</button>
      </nav>}
      {!history && !self && total > 0 && !loading && <button type="button" className="ws-btn is-danger account-wide" disabled={busy}
        onClick={() => setAction({ title: t('admin.security.signOutAllTitle'), body: t('admin.security.signOutAllBody'), label: t('admin.security.signOutAll'), done: t('admin.security.signedOutAll'), run: () => revokeSessions(accountId) })}>
        {t('admin.security.signOutAll')}
      </button>}
    </section>
    {!history && !self && <section className="account-panel">
      <h2>{t('admin.security.resetTitle')}</h2>
      <p className="ws-lede">{t('admin.security.resetHint')}</p>
      <form className="account-inline" onSubmit={event => { event.preventDefault(); setAction({ title: t('admin.security.resetConfirmTitle'), body: t('admin.security.resetConfirmBody'), label: t('admin.security.reset'), done: t('admin.security.resetDone'), run: () => resetPassword(accountId, password) }) }}>
        <label className="account-search">{t('admin.security.newPassword')}
          <input type="password" required minLength={10} autoComplete="new-password" data-bwignore="true" value={password} disabled={busy} onChange={event => setPassword(event.target.value)} placeholder={t('admin.security.newPasswordHint')} />
        </label>
        <button className="ws-btn is-danger" disabled={busy || password.length < 10}>{t('admin.security.reset')}</button>
      </form>
    </section>}
    {action && <ConfirmDialog title={action.title} confirmLabel={action.label} danger busy={busy} onCancel={() => { setAction(null); setError('') }} onConfirm={() => void runAction()}>
      <p>{action.body}</p>{error && <p role="alert" className="ws-notice is-error">{error}</p>}
    </ConfirmDialog>}
  </>
}
