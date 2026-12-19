import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronRight, RefreshCw, Search, UserPlus, X } from 'lucide-react'
import MemberAvatar from './MemberAvatar'
import ConfirmDialog from './workspace/ConfirmDialog'
import SkeletonRows from './workspace/SkeletonRows'
import Toast from './workspace/Toast'
import { createUser, listAllDivers, listUsers, type AdminDiver, type AdminUser, type PublicRole, adminError } from '../services/adminUsersApi'

type StatusFilter = 'all' | 'active' | 'disabled'
type Notice = { kind: 'ok' | 'error'; text: string } | null
const PAGE = 50

/** Administration > Users: the account directory. A row opens the account. */
export default function AdminUsers({ onManage, initialQuery = '', initialStatus = 'all', initialOffset = 0, onDirectoryChange }: {
  onManage: (id: number) => void
  initialQuery?: string
  initialStatus?: StatusFilter
  initialOffset?: number
  onDirectoryChange?: (query: string, status: StatusFilter, offset: number) => void
}) {
  const { t } = useTranslation()
  const [users, setUsers] = useState<AdminUser[]>([])
  const [total, setTotal] = useState(0)
  const [query, setQuery] = useState(initialQuery)
  const [offset, setOffset] = useState(initialOffset)
  const [statusFilter, setStatusFilter] = useState<StatusFilter>(initialStatus)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [notice, setNotice] = useState<Notice>(null)
  const [showCreate, setShowCreate] = useState(false)

  const request = useRef(0)
  const refresh = useCallback(async (signal?: AbortSignal) => {
    const token = ++request.current
    setLoading(true)
    setFailed(false)
    try {
      const directory = await listUsers({
        q: query.trim() || undefined,
        limit: PAGE, offset,
        is_active: statusFilter === 'all' ? undefined : statusFilter === 'active',
      })
      if (signal?.aborted || token !== request.current) return
      if (!directory.users.length && offset > 0) { setOffset(0); return }
      setUsers(directory.users)
      setTotal(directory.total)
    } catch {
      if (token === request.current && !signal?.aborted) { setFailed(true); setUsers([]); setTotal(0) }
    } finally {
      if (!signal?.aborted && token === request.current) setLoading(false)
    }
  }, [query, statusFilter, offset])

  useEffect(() => {
    if (query !== initialQuery || statusFilter !== initialStatus || offset !== initialOffset) onDirectoryChange?.(query, statusFilter, offset)
  }, [query, statusFilter, offset, initialQuery, initialStatus, initialOffset, onDirectoryChange])

  const typing = useRef(false)
  useEffect(() => {
    const controller = new AbortController()
    request.current++
    setLoading(true)
    const timer = window.setTimeout(() => { typing.current = false; void refresh(controller.signal) }, typing.current ? 220 : 0)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [refresh])

  const filters: [StatusFilter, string][] = [['all', t('admin.users.filterAll')], ['active', t('admin.users.filterActive')], ['disabled', t('admin.users.filterDisabled')]]
  const filtered = !!query || statusFilter !== 'all'
  const role = (user: AdminUser) => t(user.is_admin ? 'roles.Administrator' : 'roles.Diver')

  return (
    <div className="directory">
      <div className="directory-tools">
        <div className="ws-search">
          <Search size={19} aria-hidden />
          <input type="search" aria-label={t('admin.users.search')} placeholder={t('admin.users.searchPlaceholder')} value={query}
            onChange={event => { typing.current = true; setQuery(event.target.value); setOffset(0); setNotice(null) }} />
          {query && <button type="button" aria-label={t('community.clear')} onClick={() => { setQuery(''); setOffset(0) }}><X size={18} aria-hidden /></button>}
        </div>
        <button type="button" className="ws-btn is-primary directory-create" onClick={() => { setNotice(null); setShowCreate(true) }}>
          <UserPlus size={17} aria-hidden /><span>{t('admin.users.create')}</span>
        </button>
      </div>
      <div className="directory-filters">
        <div className="ws-chips" role="group" aria-label={t('admin.users.filter')}>
          {filters.map(([id, label]) => <button key={id} type="button" className="ws-chip" aria-pressed={statusFilter === id}
            onClick={() => { typing.current = false; setStatusFilter(id); setOffset(0); setNotice(null) }}>{label}</button>)}
        </div>
        <span className="directory-count" aria-live="polite">{!loading && !failed && t('admin.users.count', { count: total })}</span>
        <button type="button" className="ws-btn is-icon directory-refresh" onClick={() => { setNotice(null); void refresh() }} disabled={loading} aria-label={t('admin.refresh')} title={t('admin.refresh')}>
          <RefreshCw size={17} className={loading ? 'animate-spin' : ''} aria-hidden />
        </button>
      </div>

      {notice?.kind === 'error' && <p role="alert" className="ws-notice is-error">{notice.text}</p>}
      <Toast message={notice?.kind === 'ok' ? notice.text : ''} onDone={() => setNotice(null)} />
      {failed && <p role="alert" className="ws-notice is-error">{t('admin.users.loadError')} <button type="button" onClick={() => void refresh()}>{t('common.retry')}</button></p>}

      {loading && users.length === 0 ? <SkeletonRows count={8} height={73} avatar={46} />
        : failed ? null
        : users.length === 0 ? <div className="ws-empty">
          {t(filtered ? 'admin.users.noMatch' : 'admin.users.none')}
          {filtered && <button type="button" className="ws-link mx-auto block" onClick={() => { setQuery(''); setStatusFilter('all'); setOffset(0) }}>{t('admin.users.clearFilters')}</button>}
        </div>
        : (
        // The phone layout stacks cells, which drops native table semantics: roles restore them.
        <table role="table" className="directory-table" aria-busy={loading}>
          <caption className="sr-only">{t('admin.users.count', { count: total })}</caption>
          <thead role="rowgroup">
            <tr role="row">
              <th role="columnheader" scope="col">{t('admin.users.columnUser')}</th>
              <th role="columnheader" scope="col">{t('admin.users.columnRole')}</th>
              <th role="columnheader" scope="col">{t('admin.users.columnStatus')}</th>
              <th role="columnheader" scope="col">{t('admin.users.columnDivers')}</th>
              <th role="columnheader" scope="col">{t('admin.users.columnSessions')}</th>
              <th role="columnheader" scope="col"><span className="sr-only">{t('admin.users.columnActions')}</span></th>
            </tr>
          </thead>
          <tbody role="rowgroup">
            {users.map(user => (
              <tr role="row" key={user.user_id}
                onClick={event => {
                  // Keep native table layout. A stretched button can cover adjacent rows in WebKit.
                  if (loading || (event.target as Element).closest('button')) return
                  const selection = window.getSelection()
                  if (selection && !selection.isCollapsed && event.currentTarget.contains(selection.anchorNode)) return
                  onManage(user.user_id)
                }}>
                <td role="cell">
                  <div className="directory-person">
                    <MemberAvatar member={user} size={46} />
                    <div>
                      <strong>{user.display_name}</strong>
                      <span>{user.email}</span>
                    </div>
                  </div>
                </td>
                <td role="cell" className={user.is_admin ? undefined : 'is-default'}>{role(user)}</td>
                <td role="cell" className={user.is_active ? 'is-ok' : 'is-off'}>{t(user.is_active ? 'admin.active' : 'admin.disabled')}</td>
                <td role="cell" className={(user.diver_count ?? 0) > 1 ? 'is-warn' : undefined} title={(user.diver_count ?? 0) > 1 ? t('admin.users.severalDivers') : undefined}>
                  {/* Amber says why in words: more than one diver is linked to this account. */}
                  {t((user.diver_count ?? 0) > 1 ? 'admin.users.diversSeveral' : 'admin.users.divers', { count: user.diver_count ?? 0 })}
                </td>
                <td role="cell">{t('admin.users.sessions', { count: user.live_sessions })}</td>
                <td role="cell">
                  <button type="button" className="directory-manage" disabled={loading} onClick={() => onManage(user.user_id)}
                    aria-label={t('admin.users.manage', { name: user.display_name })}>
                    <ChevronRight size={19} aria-hidden />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {total > PAGE && <nav aria-label={t('admin.users.pages')} className="directory-pages">
        <span>{t('admin.range', { from: offset + 1, to: Math.min(offset + users.length, total), total })}</span>
        <button type="button" className="ws-btn" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - PAGE))}>{t('admin.previous')}</button>
        <button type="button" className="ws-btn" disabled={offset + PAGE >= total || loading} onClick={() => setOffset(offset + PAGE)}>{t('admin.next')}</button>
      </nav>}

      {showCreate && <CreateUser onClose={() => setShowCreate(false)} onCreated={user => {
        setShowCreate(false)
        setNotice({ kind: 'ok', text: t('admin.users.created', { email: user.email, role: role(user) }) })
        void refresh()
      }} />}
    </div>
  )
}

function CreateUser({ onClose, onCreated }: { onClose: () => void; onCreated: (user: AdminUser) => void }) {
  const { t } = useTranslation()
  const [divers, setDivers] = useState<AdminDiver[]>([])
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [role, setRole] = useState<PublicRole>('diver')
  const [password, setPassword] = useState('')
  const [diverId, setDiverId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    listAllDivers().then(items => { if (current) setDivers(items) }).catch(() => { if (current) setError(t('admin.users.diversError')) })
    return () => { current = false }
  }, [t])
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (password.length < 10) { setError(t('admin.users.passwordShort')); return }
    if (role === 'administrator' && !diverId) { setError(t('admin.users.adminNeedsDiver')); return }
    setBusy(true); setError('')
    try {
      onCreated(await createUser({ email: email.trim(), display_name: name.trim() || undefined, role, password, diver_id: diverId ? Number(diverId) : undefined }))
    } catch (reason) {
      setError(adminError(reason, t))
    } finally { setBusy(false) }
  }
  return <ConfirmDialog form title={t('admin.users.createTitle')} busy={busy} onCancel={onClose}>
    <form onSubmit={submit} className="ws-form">
      <label>{t('admin.email')}<input type="email" value={email} onChange={event => setEmail(event.target.value)} required /></label>
      <label>{t('admin.users.nameOptional')}<input type="text" value={name} onChange={event => setName(event.target.value)} maxLength={120} /></label>
      <label>{t('admin.role')}
        <select value={role} onChange={event => setRole(event.target.value as PublicRole)}>
          <option value="diver">{t('roles.Diver')}</option>
          <option value="administrator">{t('roles.Administrator')}</option>
        </select>
      </label>
      <label>{t('admin.users.password')}
        <input type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="new-password" data-bwignore="true" minLength={10} required />
      </label>
      <label>{t(role === 'administrator' ? 'admin.users.diverRequired' : 'admin.users.diverOptional')}
        <select value={diverId} onChange={event => setDiverId(event.target.value)}>
          <option value="">{t('admin.users.noDiver')}</option>
          {divers.map(diver => <option key={diver.diver_id} value={diver.diver_id}>{diver.display_name} ({diver.canonical_name})</option>)}
        </select>
      </label>
      {error && <p role="alert" className="ws-notice is-error">{error}</p>}
      <div className="ws-dialog-actions">
        <button type="button" className="ws-btn" disabled={busy} onClick={onClose}>{t('common.cancel')}</button>
        <button type="submit" className="ws-btn is-primary" disabled={busy}>{busy ? t('admin.users.creating') : t('admin.users.createAction')}</button>
      </div>
    </form>
  </ConfirmDialog>
}
