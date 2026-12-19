import { useCallback, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Copy, Mail, RefreshCw, Search, X } from 'lucide-react'
import ConfirmDialog from './workspace/ConfirmDialog'
import Toast from './workspace/Toast'
import SkeletonRows from './workspace/SkeletonRows'
import {
  createDiverInvite,
  listAllDivers,
  listLiveInvites,
  revokeDiverInvite,
  type AdminDiver,
  type AdminDiverInvite,
  adminError,
} from '../services/adminUsersApi'

/**
 * Admin invitations: mint a one-time signup link for a diver name that has
 * clips but no account yet.
 *
 * The raw token is returned exactly once, inside `invite_url`'s fragment —
 * the server only keeps its SHA-256 hash. So the link is shown here right
 * after creation (with a copy button) and never again; re-sending means
 * minting a fresh link, which supersedes the previous one.
 */

const INVITE_PAGE_SIZE = 50

export default function AdminDiverInvites() {
  const { t, i18n } = useTranslation()
  const stamp = (value: string | null) => value ? new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value)) : '—'
  // The diver being invited (the sheet asks for an optional email), or the link being revoked.
  const [target, setTarget] = useState<AdminDiver | null>(null)
  const [revoking, setRevoking] = useState<AdminDiverInvite | null>(null)
  const [done, setDone] = useState('')
  const [divers, setDivers] = useState<AdminDiver[]>([])
  const [invites, setInvites] = useState<AdminDiverInvite[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  // Below 1024px one list shows at a time; wider, both sit side by side.
  const [list, setList] = useState<'invite' | 'sent'>('invite')

  // The just-minted link: the only place it can ever be read back.
  const [issued, setIssued] = useState<AdminDiverInvite | null>(null)
  const [copied, setCopied] = useState(false)
  const [sentTo, setSentTo] = useState('')
  const [email, setEmail] = useState('')

  const refresh = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    setError(null)
    setFailed(false)
    try {
      const [directory, live] = await Promise.all([
        listAllDivers(),
        listLiveInvites({ limit: INVITE_PAGE_SIZE, offset }),
      ])
      setDivers(directory)
      if (offset > 0 && !live.invites.length) setOffset(0)
      setInvites(live.invites)
      setTotal(live.total)
    } catch (reason) {
      setFailed(true)
      setError(adminError(reason, t))
    } finally {
      setLoading(false)
    }
  }, [offset])

  useEffect(() => {
    void refresh()
  }, [refresh, offset])

  const unclaimed = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return divers
      .filter((d) => !d.bound_to_user)
      .filter((d) => !needle || `${d.display_name} ${d.canonical_name} ${d.diver_id}`.toLowerCase().includes(needle))
  }, [divers, query])

  async function issue(diverId: number) {
    setBusyId(diverId)
    setCopied(false)
    setError(null)
    try {
      const created = await createDiverInvite(diverId, email.trim() || undefined)
      setSentTo(email.trim())
      setIssued(created)
      setEmail('')
      setTarget(null)
      await refresh(true)
    } catch (reason) {
      setError(adminError(reason, t))
    } finally {
      setBusyId(null)
    }
  }

  async function revoke(inviteId: number) {
    setBusyId(inviteId)
    setError(null)
    try {
      await revokeDiverInvite(inviteId)
      setIssued((current) => (current?.invite_id === inviteId ? null : current))
      setRevoking(null)
      setDone(t('admin.invites.revokedDone'))
      await refresh(true)
    } catch (reason) {
      setError(adminError(reason, t))
    } finally {
      setBusyId(null)
    }
  }

  async function copyLink() {
    const url = issued?.invite_url
    if (!url) return
    try {
      await navigator.clipboard.writeText(url)
      setCopied(true)
    } catch {
      // Clipboard denied: surface the link so it is never lost.
      setCopied(false)
      setError(t('admin.invites.copyFailed', { url }))
    }
  }

  const paging = busyId !== null || loading
  return (
    <div className="admin-invites" data-list={list}>
      <div className="admin-head is-repeat">
        <div><h2>{t('admin.invites.title')}</h2><p className="ws-lede">{t('admin.invites.hint')}</p></div>
        <button type="button" className="ws-btn is-icon" disabled={paging} onClick={() => void refresh()} aria-label={t('admin.refresh')} title={t('admin.refresh')}>
          <RefreshCw size={17} aria-hidden className={loading ? 'animate-spin' : ''} />
        </button>
      </div>
        {issued?.invite_url && (
          <div className="account-issued" role="status">
            <strong>{t('admin.invites.ready', { name: issued.diver_name ?? `#${issued.diver_id}` })}</strong>
            <code>{issued.invite_url}</code>
            {issued.email_sent === true && <small className="is-ok"><Mail aria-hidden className="mr-1 inline h-3.5 w-3.5" />{t('admin.invites.emailed', { email: sentTo })}</small>}
            {issued.email_sent === false && <small className="is-warn">{t('admin.invites.emailFailed')}{issued.email_error ? ` (${issued.email_error})` : ''}</small>}
            <small>{t('admin.invites.once')}</small>
            <div className="account-inline">
              <button type="button" className="ws-btn is-primary" onClick={() => void copyLink()}><Copy size={16} aria-hidden />{t(copied ? 'admin.copiedShort' : 'admin.invites.copy')}</button>
              <button type="button" className="ws-btn" onClick={() => { setIssued(null); setCopied(false) }}>{t('common.close')}</button>
            </div>
          </div>
        )}

        {error && !target && !revoking && <p role="alert" className="ws-notice is-error">{error}{failed && <button type="button" onClick={() => void refresh()}>{t('common.retry')}</button>}</p>}

      <div className="ws-chips admin-invites-switch" role="group" aria-label={t('admin.invites.title')}>
        <button type="button" className="ws-chip" aria-pressed={list === 'invite'} onClick={() => setList('invite')}>{t('admin.invites.toInvite')}{!loading && ` ${divers.filter(d => !d.bound_to_user).length}`}</button>
        <button type="button" className="ws-chip" aria-pressed={list === 'sent'} onClick={() => setList('sent')}>{t('admin.invites.outstanding')}{!loading && ` ${total}`}</button>
      </div>
      <section className="admin-block admin-invites-todo" aria-labelledby="invites-todo">
        <h2 id="invites-todo">{t('admin.invites.toInvite')}</h2>
        <div className="ws-search">
          <Search size={19} aria-hidden />
          <input type="search" aria-label={t('admin.invites.find')} placeholder={t('admin.invites.findPlaceholder')} value={query} onChange={(event) => setQuery(event.target.value)} />
          {query && <button type="button" aria-label={t('community.clear')} onClick={() => setQuery('')}><X size={18} aria-hidden /></button>}
        </div>
        {loading && !unclaimed.length ? <SkeletonRows count={4} height={64} avatar={0} />
          : failed && !divers.length ? null
          : !unclaimed.length ? <p className="ws-empty">{t(query ? 'admin.invites.noMatch' : 'admin.invites.allClaimed')}</p>
          : <ul className="admin-list">
            {unclaimed.map((diver) => (
              <li key={diver.diver_id} className="account-row">
                <div>
                  <strong>{diver.display_name}</strong>
                  <small>#{diver.diver_id} · {diver.canonical_name}{diver.has_live_invite ? ` · ${t('admin.invites.outstandingShort')}` : ''}{!diver.active ? ` · ${t('admin.invites.inactive')}` : ''}</small>
                </div>
                <button type="button" className="ws-btn" disabled={paging} onClick={() => { setError(null); setEmail(''); setTarget(diver) }}>
                  {t(diver.has_live_invite ? 'admin.invites.replace' : 'admin.invites.invite')}
                </button>
              </li>
            ))}
          </ul>}
      </section>

      {!(failed && !invites.length) && <section className="admin-block admin-invites-sent">
        <h2>{t('admin.invites.outstanding')}{total > 0 && <span>{total}</span>}</h2>
        {!invites.length ? loading ? <SkeletonRows count={2} height={64} avatar={0} /> : <p className="ws-empty">{t('admin.invites.none')}</p>
          : <ul className="admin-list">
            {invites.map((invite) => (
              <li key={invite.invite_id} className="account-row">
                <div>
                  <strong>{invite.diver_name ?? `#${invite.diver_id}`}</strong>
                  <small>
                    <span className={invite.status === 'live' ? 'is-ok' : invite.status === 'used' ? undefined : 'is-warn'}>{t(`admin.invites.status.${invite.status}`, invite.status)}</span>
                    {' · '}{t('admin.invites.expires', { date: stamp(invite.expires_at) })}
                  </small>
                  <small>{t('admin.invites.created', { date: stamp(invite.created_at) })}</small>
                </div>
                {invite.status === 'live' && <button type="button" className="ws-btn is-danger" disabled={paging} onClick={() => { setError(null); setRevoking(invite) }}>{t('admin.invites.revoke')}</button>}
              </li>
            ))}
          </ul>}
        {(total > INVITE_PAGE_SIZE || offset > 0) && (
          <nav className="directory-pages" aria-label={t('admin.pages')}>
            <span>{t('admin.range', { from: offset + 1, to: Math.min(offset + INVITE_PAGE_SIZE, total), total })}</span>
            <button type="button" className="ws-btn" disabled={offset === 0 || paging} onClick={() => setOffset(Math.max(0, offset - INVITE_PAGE_SIZE))}>{t('admin.previous')}</button>
            <button type="button" className="ws-btn" disabled={offset + INVITE_PAGE_SIZE >= total || paging} onClick={() => setOffset(offset + INVITE_PAGE_SIZE)}>{t('admin.next')}</button>
          </nav>
        )}
      </section>}

      {target && <ConfirmDialog form title={t('admin.invites.sheetTitle', { name: target.display_name })} busy={busyId !== null} onCancel={() => setTarget(null)}>
        <form className="ws-form" onSubmit={event => { event.preventDefault(); void issue(target.diver_id) }}>
          <p className="ws-lede">{t(target.has_live_invite ? 'admin.invites.sheetReplace' : 'admin.invites.sheetHint')}</p>
          <label>{t('admin.invites.email')}
            <input type="email" autoComplete="off" value={email} onChange={(event) => setEmail(event.target.value)} disabled={busyId !== null} />
          </label>
          {error && <p role="alert" className="ws-notice is-error">{error}</p>}
          <div className="ws-dialog-actions">
            <button type="button" className="ws-btn" disabled={busyId !== null} onClick={() => setTarget(null)}>{t('common.cancel')}</button>
            <button type="submit" className="ws-btn is-primary" disabled={busyId !== null}>{busyId !== null ? t('common.working') : t(email.trim() ? 'admin.invites.send' : 'admin.invites.createLink')}</button>
          </div>
        </form>
      </ConfirmDialog>}
      <Toast message={done} onDone={() => setDone('')} />
      {revoking && <ConfirmDialog title={t('admin.invites.revokeTitle', { name: revoking.diver_name ?? `#${revoking.diver_id}` })} confirmLabel={t('admin.invites.revoke')} danger
        busy={busyId !== null} onCancel={() => setRevoking(null)} onConfirm={() => void revoke(revoking.invite_id)}>
        <p>{t('admin.invites.revokeBody')}</p>
        {error && <p role="alert" className="ws-notice is-error">{error}</p>}
      </ConfirmDialog>}
    </div>
  )
}
