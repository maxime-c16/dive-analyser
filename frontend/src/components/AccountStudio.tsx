import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ArrowRight, ChevronRight, Plus, Search } from 'lucide-react'
import { bindDiver, unbindDiver, getAccountStudio, listAllDivers, previewBinding, type AccountStudio as StudioData, type AdminUser, type AdminDiver, type BindingPreview } from '../services/adminUsersApi'
import AccountInvestigation from './AccountInvestigation'
import ConfirmDialog from './workspace/ConfirmDialog'
import Toast from './workspace/Toast'
import SkeletonRows from './workspace/SkeletonRows'

const PAGE = 8

/** Dive access: the divers this account owns. Linking or unlinking is two
 * steps: pick the diver, then confirm with the counted effect in front of you. */
export default function AccountStudio({ user, onRefresh }: { user: AdminUser; onRefresh: () => Promise<void> }) {
  const { t } = useTranslation()
  const [data, setData] = useState<StudioData | null>(null)
  const [divers, setDivers] = useState<AdminDiver[]>([])
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [reload, setReload] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  // The diver whose effect is being counted, then the counted change awaiting confirmation.
  const [counting, setCounting] = useState<number | null>(null)
  const [staged, setStaged] = useState<BindingPreview | null>(null)
  const [changed, setChanged] = useState(false)
  const [picking, setPicking] = useState(false)
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    let live = true
    setError('')
    async function load() {
      const [first, directory] = await Promise.all([getAccountStudio(user.user_id), listAllDivers()])
      const bindings = [...(first.bindings ?? [])]
      for (let start = 50; start < first.total; start += 50) {
        const page = await getAccountStudio(user.user_id, start)
        bindings.push(...page.bindings)
        if (!page.bindings.length) break
      }
      if (live) { setData({ ...first, bindings, total: first.total ?? bindings.length }); setDivers(directory); setOffset(0) }
    }
    void load().catch(reason => { if (live) setError(String(reason.message ?? reason)) })
    return () => { live = false }
  }, [user.user_id, user.is_active, user.is_admin, reload])
  async function stage(diverId: number, bound: boolean) {
    if (busy) return
    setBusy(true); setCounting(diverId); setError(''); setNotice(''); setChanged(false)
    try { setStaged(await previewBinding(user.user_id, diverId, bound)); setPicking(false) }
    catch (reason) { setError(String((reason as Error).message)) }
    finally { setBusy(false); setCounting(null) }
  }
  async function apply() {
    if (!staged) return
    setBusy(true); setError('')
    try {
      // Count again at the last moment: what is confirmed is what is applied.
      const latest = await previewBinding(user.user_id, staged.diver_id, staged.proposed_bound)
      if (JSON.stringify(latest) !== JSON.stringify(staged)) { setStaged(latest); setChanged(true); return }
      const waiting = staged.proposed_bound ? (await bindDiver(user.user_id, staged.diver_id)).clips_waiting ?? 0 : 0
      if (!staged.proposed_bound) await unbindDiver(user.user_id, staged.diver_id)
      setStaged(null); setChanged(false); setNotice(waiting ? t('admin.studio.updatedEmail', { count: waiting }) : t('admin.studio.updated')); setReload(v => v + 1); setRevision(v => v + 1)
      await onRefresh()
    } catch (reason) { setError(String((reason as Error).message)) } finally { setBusy(false) }
  }
  const linked = new Set(data?.bindings.map(b => b.diver_id))
  const needle = query.trim().toLowerCase()
  const candidates = divers.filter(d => !linked.has(d.diver_id) && `${d.display_name} ${d.canonical_name} ${d.diver_id}`.toLowerCase().includes(needle))
  const grant = staged?.proposed_bound
  const sheetOpen = picking || !!staged
  return <>
    {error && !sheetOpen && <p role="alert" className="ws-notice is-error">{error} <button type="button" disabled={busy} onClick={() => setReload(v => v + 1)}>{t('common.retry')}</button></p>}
    <Toast message={notice} onDone={() => setNotice('')} />
    <section className="account-panel">
      <div className="account-panel-head">
        <div>
          <h2>{t('admin.studio.linkedTitle')}{data && data.total > 0 && <span>{data.total}</span>}</h2>
          <p className="ws-lede">{t('admin.studio.linkedHint')}</p>
        </div>
        <button type="button" className="ws-btn is-primary" disabled={busy || !data} onClick={() => { setError(''); setQuery(''); setPicking(true) }}><Plus size={17} aria-hidden />{t('admin.studio.addTitle')}</button>
      </div>
      {!data && !error && <SkeletonRows count={2} height={64} avatar={0} />}
      {data?.bindings.slice(offset, offset + PAGE).map(binding => (
        <div className="account-row" key={binding.diver_id}>
          <div>
            <strong>{binding.display_name}</strong>
            <small>{t('admin.studio.dives', { count: binding.dive_count })} · {t(user.is_active ? 'admin.studio.fullAccess' : 'admin.studio.blocked')}</small>
          </div>
          <button type="button" className="ws-btn is-danger" disabled={busy} aria-busy={counting === binding.diver_id} onClick={() => void stage(binding.diver_id, false)}>
            {counting === binding.diver_id ? t('common.working') : t('admin.studio.unlink')}
          </button>
        </div>
      ))}
      {data && !data.total && <p className="ws-empty">{t('admin.studio.noLinked')}</p>}
      {data && data.total > PAGE && <nav className="directory-pages" aria-label={t('admin.pages')}>
        <span>{t('admin.range', { from: offset + 1, to: Math.min(offset + PAGE, data.total), total: data.total })}</span>
        <button type="button" className="ws-btn" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - PAGE))}>{t('admin.previous')}</button>
        <button type="button" className="ws-btn" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>{t('admin.next')}</button>
      </nav>}
      {data && <dl className="account-facts">
        <div><dt>{t('admin.studio.viewable')}</dt><dd>{data.viewable_dives}</dd></div>
        <div><dt>{t('admin.studio.manageable')}</dt><dd>{data.manageable_dives}</dd></div>
      </dl>}
    </section>
    <details className="account-diagnose">
      <summary><span>{t('admin.studio.diagnose')}</span><ChevronRight size={18} aria-hidden /></summary>
      <AccountInvestigation refreshToken={revision} accountId={user.user_id} onResolve={id => void stage(id, true)} />
      <section className="account-panel">
        <h2>{t('admin.studio.permissions')}</h2>
        <div className="account-row"><div><strong>{t('admin.studio.permAdmin')}</strong><small>{t('admin.studio.permAdminHint')}</small></div><span>{t(user.is_active && user.is_admin ? 'admin.check.allowed' : 'admin.check.denied')}</span></div>
        <div className="account-row"><div><strong>{t('admin.studio.permManage')}</strong><small>{t('admin.studio.permManageHint')}</small></div><span>{data ? t('admin.studio.dives', { count: data.manageable_dives }) : '…'}</span></div>
        <div className="account-row"><div><strong>{t('admin.studio.permView')}</strong><small>{t('admin.studio.permViewHint')}</small></div><span>{t(user.is_active ? 'admin.check.allowed' : 'admin.check.denied')}</span></div>
      </section>
    </details>
    {picking && !staged && <ConfirmDialog form title={t('admin.studio.addTitle')} busy={busy} onCancel={() => setPicking(false)}>
      <div className="ws-form">
        <p className="ws-lede">{t('admin.studio.addHint')}</p>
        <div className="ws-search">
          <Search size={19} aria-hidden />
          <input type="search" aria-label={t('admin.studio.find')} value={query} onChange={e => setQuery(e.target.value)} placeholder={t('admin.studio.findPlaceholder')} />
        </div>
        {error && <p role="alert" className="ws-notice is-error">{error}</p>}
        <div className="account-pick">
          {candidates.slice(0, 30).map(d => <button type="button" key={d.diver_id} className="account-row" disabled={busy} aria-busy={counting === d.diver_id} onClick={() => void stage(d.diver_id, true)}>
            <div>
              <strong>{d.display_name}</strong>
              <small>#{d.diver_id} · {t(d.bound_to_user ? 'admin.studio.stateOther' : 'admin.studio.stateFree')}{!d.active ? ` · ${t('admin.invites.inactive')}` : ''}</small>
            </div>
            <span>{counting === d.diver_id ? t('common.working') : t('admin.studio.link')}</span>
          </button>)}
          {!candidates.length && <p className="ws-empty">{t('admin.studio.noMatch')}</p>}
          {candidates.length > 30 && <p className="account-hint">{t('admin.studio.refine')}</p>}
        </div>
        <div className="ws-dialog-actions"><button type="button" className="ws-btn" disabled={busy} onClick={() => setPicking(false)}>{t('common.close')}</button></div>
      </div>
    </ConfirmDialog>}
    {staged && <ConfirmDialog title={t(grant ? 'admin.studio.confirmLink' : 'admin.studio.confirmUnlink', { diver: staged.display_name, name: user.display_name })}
      confirmLabel={t(grant ? 'admin.studio.link' : 'admin.studio.unlink')} danger={!grant} busy={busy} onCancel={() => { setStaged(null); setChanged(false); setError('') }} onConfirm={() => void apply()}>
      {changed && <p role="status" className="ws-notice is-warning">{t('admin.studio.previewChanged')}</p>}
      <div className="studio-impact" aria-label={t('admin.studio.previewAria')}>{(['view', 'manage'] as const).map(key => <div key={key}>
        <span>{t(key === 'view' ? 'admin.studio.viewing' : 'admin.studio.editing')}</span>
        <strong>{staged.before[key]} <ArrowRight size={16} aria-label={t('admin.studio.becomes')} /> {staged.after[key]}</strong>
      </div>)}</div>
      <p>{t('admin.studio.previewKept', { accounts: staged.other_accounts, dives: staged.public_dives })}</p>
      {!staged.account_active && <p className="ws-notice is-warning">{t('admin.studio.previewDisabled')}</p>}
      {error && <p role="alert" className="ws-notice is-error">{error}</p>}
    </ConfirmDialog>}
  </>
}
