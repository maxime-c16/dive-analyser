import { MobileShellActions } from '../navigation/mobileShellActions'
import MemberAvatar from '../components/MemberAvatar'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, Copy, History, KeyRound, Link2, UserRound } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { adminError, getUser, updateUser, type AdminUser } from '../services/adminUsersApi'
import AccountStudio from '../components/AccountStudio'
import AccountSecurity from '../components/AccountSecurity'
import Toast from '../components/workspace/Toast'
import ConfirmDialog from '../components/workspace/ConfirmDialog'
import WorkspaceTabs from '../components/workspace/WorkspaceTabs'
import SkeletonRows from '../components/workspace/SkeletonRows'
import './AdminAccount.css'

const icons = { profile: UserRound, access: Link2, security: KeyRound, history: History } as const
export type AccountSection = keyof typeof icons
const sectionIds = Object.keys(icons) as AccountSection[]
/** Older links named the sections differently. */
export function accountSection(value: string | null): AccountSection {
  if (value === 'overview' || value === 'support') return 'access'
  if (value === 'lifecycle') return 'profile'
  return sectionIds.find(id => id === value) ?? 'profile'
}
type Confirm = { title: string; body: string; label: string; danger?: boolean; action: () => Promise<void> }

export function AccountWorkspace({ accountId, currentUserId, onBack, section: requested, onSection, renderExtra }: {
  accountId: number; currentUserId?: number; onBack: () => void;
  section: string; onSection: (section: string) => void; renderExtra?: (section: string, user: AdminUser, refresh: () => Promise<void>) => ReactNode;
}) {
  const { t, i18n } = useTranslation()
  const section = accountSection(requested)
  const [user, setUser] = useState<AdminUser | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [confirm, setConfirm] = useState<Confirm | null>(null)
  // Name and email are edited in their own sheet, so the screen opens on the person, not on a form.
  const [editing, setEditing] = useState<{ name: string; email: string } | null>(null)
  // Arriving on an account puts focus on its name.
  const title = useRef<HTMLHeadingElement>(null)
  const loadedId = user?.user_id
  useEffect(() => { if (loadedId) title.current?.focus({ preventScroll: true }) }, [loadedId])
  const self = accountId === currentUserId
  async function refresh() { const value = await getUser(accountId); setUser(value) }
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let live = true
    setUser(null); setError(''); setNotice('')
    getUser(accountId).then(value => { if (live) setUser(value) }).catch(reason => { if (live) setError(String(reason.message ?? reason)) })
    return () => { live = false }
  }, [accountId, attempt])
  async function mutate(action: () => Promise<void>, success: string) {
    setBusy(true); setError(''); setNotice('')
    try { await action(); setNotice(success); setConfirm(null); setEditing(null) } catch (reason) { setError(adminError(reason, t)) } finally { setBusy(false) }
  }
  const change = (patch: Parameters<typeof updateUser>[1], success: string) => mutate(async () => { setUser(await updateUser(accountId, patch)) }, success)
  async function copy(value: string) { try { await navigator.clipboard.writeText(value); setNotice(t('admin.copied')) } catch { setError(t('admin.copyFailed')) } }
  const back = <button type="button" className="ws-round" aria-label={t('admin.account.backToUsers')} onClick={onBack}><ArrowLeft size={23} aria-hidden /></button>
  if (!user) return <div className="account-workspace">
    <div className="workspace-title">{back}<h1>{t('admin.tabs.users')}</h1><MobileShellActions /></div>
    {error ? <p role="alert" className="ws-notice is-error">{t('admin.account.loadError')} <button type="button" onClick={() => setAttempt(value => value + 1)}>{t('common.retry')}</button></p>
      : <SkeletonRows count={1} height={112} avatar={72} />}
  </div>
  const date = (value: string | null) => value ? new Date(value).toLocaleDateString(i18n.language, { dateStyle: 'medium' }) : t('admin.notRecorded')
  const roleName = (admin: boolean) => t(admin ? 'roles.Administrator' : 'roles.Diver')
  const sheetOpen = !!confirm || !!editing
  const content = section === 'access' ? <AccountStudio user={user} onRefresh={refresh}/> : section === 'profile' ? <>
    <div className="account-panel">
      {/* The role first: it is what an administrator most often comes here to change. */}
      <div className="account-row">
        <div>
          <strong>{t('admin.role')} · {roleName(user.is_admin)}</strong>
          <small>{t(self ? 'admin.account.selfRole' : 'admin.account.roleHint')}</small>
        </div>
        {!self && <button type="button" className="ws-btn" disabled={busy}
          onClick={() => { setError(''); setConfirm({
            title: t('admin.account.roleConfirmTitle', { name: user.display_name, role: roleName(!user.is_admin).toLocaleLowerCase(i18n.language) }),
            body: t('admin.account.roleConfirmBody'), label: t(user.is_admin ? 'admin.account.makeMember' : 'admin.account.makeAdmin'),
            action: () => change({ role: user.is_admin ? 'diver' : 'administrator' }, t('admin.account.roleSaved')) }) }}>
          {t(user.is_admin ? 'admin.account.makeMember' : 'admin.account.makeAdmin')}
        </button>}
      </div>
      <div className="account-row">
        <div>
          <strong>{t('admin.account.status')} · <span className={user.is_active ? 'is-ok' : 'is-off'}>{t(user.is_active ? 'admin.active' : 'admin.disabled')}</span></strong>
          <small>{t(self ? 'admin.account.selfStatus' : user.is_active ? 'admin.account.suspendHint' : 'admin.account.restoreHint')}</small>
        </div>
        {!self && <button type="button" className={`ws-btn${user.is_active ? ' is-danger' : ''}`} disabled={busy}
          onClick={() => { setError(''); setConfirm(user.is_active
            ? { title: t('admin.account.suspendTitle', { name: user.display_name }), body: t('admin.account.suspendBody', { count: user.live_sessions }), label: t('admin.account.suspend'), danger: true,
              action: () => change({ is_active: false }, t('admin.account.suspended')) }
            : { title: t('admin.account.restoreTitle', { name: user.display_name }), body: t('admin.account.restoreBody'), label: t('admin.account.restore'),
              action: () => change({ is_active: true }, t('admin.account.restored')) }) }}>
          {t(user.is_active ? 'admin.account.suspend' : 'admin.account.restore')}
        </button>}
      </div>
      <div className="account-row">
        <div>
          <strong>{t('admin.account.identity')}</strong>
          <small>{user.display_name} · {user.email}</small>
        </div>
        <button type="button" className="ws-btn" disabled={busy} onClick={() => { setError(''); setEditing({ name: user.display_name, email: user.email }) }}>{t('admin.account.editIdentity')}</button>
      </div>
    </div>
    <dl className="account-facts">
      <div><dt>{t('admin.account.linkedDivers')}</dt><dd>{user.diver_binding_total ?? 0}</dd></div>
      <div><dt>{t('admin.account.liveSessions')}</dt><dd>{user.live_sessions}</dd></div>
      <div><dt>{t('admin.account.created')}</dt><dd>{date(user.created_at)}</dd></div>
    </dl>
  </> : renderExtra?.(section, user, refresh)
  return <div className="account-workspace" data-section={section}>
    <div className="workspace-title">{back}<h1 ref={title} tabIndex={-1}>{user.display_name}</h1><MobileShellActions /></div>
    <header className="account-header">
      <MemberAvatar member={user} size={72} />
      <div>
        <div className="account-email">
          <span title={user.email}>{user.email}</span><button type="button" aria-label={t('admin.account.copyEmail')} onClick={() => void copy(user.email)}><Copy size={16} aria-hidden /></button>
        </div>
        <div className="account-header-badges">
          <span className={user.is_active ? 'is-ok' : 'is-off'}>{t(user.is_active ? 'admin.active' : 'admin.disabled')}</span>
          <span>{roleName(user.is_admin)}</span>
          <span>#{user.user_id}</span>
          {self && <span>{t('admin.account.you')}</span>}
        </div>
      </div>
    </header>
    <WorkspaceTabs className="is-fit" label={t('admin.account.sections')} value={section} onChange={onSection}
      items={sectionIds.map(id => ({ id, label: t(`admin.account.tab.${id}`), icon: icons[id] }))} />
    <section aria-label={t(`admin.account.tab.${section}`)} className="account-content">
      {error && !sheetOpen && <p role="alert" className="ws-notice is-error">{error}</p>}
      {content}
    </section>
    <Toast message={notice} onDone={() => setNotice('')} />
    {editing && <ConfirmDialog form title={t('admin.account.editIdentityTitle')} busy={busy} onCancel={() => { setEditing(null); setError('') }}>
      <form className="ws-form" onSubmit={event => { event.preventDefault(); void change({ display_name: editing.name.trim(), email: editing.email.trim() }, t('admin.account.saved')) }}>
        <label>{t('admin.account.name')}<input required maxLength={120} value={editing.name} disabled={busy} onChange={event => setEditing({ ...editing, name: event.target.value })} /></label>
        <label>{t('admin.account.email')}<input type="email" required maxLength={255} value={editing.email} disabled={busy} onChange={event => setEditing({ ...editing, email: event.target.value })} /></label>
        {error && <p role="alert" className="ws-notice is-error">{error}</p>}
        <div className="ws-dialog-actions">
          <button type="button" className="ws-btn" disabled={busy} onClick={() => { setEditing(null); setError('') }}>{t('common.cancel')}</button>
          <button type="submit" className="ws-btn is-primary" disabled={busy || (editing.name.trim() === user.display_name && editing.email.trim() === user.email)}>{busy ? t('common.working') : t('admin.account.save')}</button>
        </div>
      </form>
    </ConfirmDialog>}
    {confirm && <ConfirmDialog title={confirm.title} confirmLabel={confirm.label} danger={confirm.danger} busy={busy} onCancel={() => { setConfirm(null); setError('') }} onConfirm={() => void confirm.action()}>
      <p>{confirm.body}</p>{error && <p role="alert" className="ws-notice is-error">{error}</p>}
    </ConfirmDialog>}
  </div>
}

export default function AdminAccount() {
  const { user } = useAuth()
  const { userId } = useParams()
  const [search, setSearch] = useSearchParams()
  const navigate = useNavigate()
  const location = useLocation()
  useEffect(() => { window.scrollTo(0, 0) }, [userId])
  const section = accountSection(search.get('section'))
  return <AccountWorkspace key={userId} accountId={Number(userId)} currentUserId={user?.user_id} section={section}
    renderExtra={(value, account, refresh) => <AccountSecurity key={value} accountId={account.user_id} section={value} self={account.user_id === user?.user_id} onRefresh={refresh} />}
    // Sections replace each other, so Back always returns to the directory as it was left.
    onSection={value => setSearch(previous => { const next = new URLSearchParams(previous); if (value === 'profile') next.delete('section'); else next.set('section', value); return next }, { replace: true, state: location.state })}
    onBack={() => { if (location.state?.fromDirectory) navigate(-1); else navigate('/admin?tab=users') }} />
}
