import './admin.css'
import { MobileShellActions } from '../navigation/mobileShellActions'
import { fmtNum } from '../utils/formatNumber'
import SignupReviews from "../components/session-video/SignupReviews"
import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { Activity, ArrowLeft, BarChart3, ChevronRight, Building2, AlertTriangle, CheckCircle2, Gift, Loader2, Mail, RefreshCw, Server, Users } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import i18n from '../i18n'
import WorkspaceTabs from '../components/workspace/WorkspaceTabs'
import SkeletonRows from '../components/workspace/SkeletonRows'
import usePhone from '../components/workspace/usePhone'
import { ConfirmHost } from '../components/workspace/confirm'
import { listHeldEmails } from '../services/depositsApi'
import { getOperationsStatus, type OperationsStatus } from '../services/operationsApi'
import { useAuth } from '../contexts/AuthContext'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import AdminUsers from '../components/AdminUsers'
import AdminDiverInvites from '../components/AdminDiverInvites'
import HeldBatchEmails from '../components/HeldBatchEmails'
import AdminClubs, { type ClubRoute } from '../components/AdminClubs'
import AdminRecap from '../components/AdminRecap'
import DiverIdStats from '../components/session-video/DiverIdStats'

function bytes(value?: number | null) {
  if (value == null) return '—'
  if (value < 1024 ** 2) return `${Math.round(value / 1024)} KiB`
  if (value < 1024 ** 3) return `${fmtNum((value / 1024 ** 2), 1)} MiB`
  return `${fmtNum((value / 1024 ** 3), 1)} GiB`
}

function stamp(value?: string | null) {
  if (!value) return '—'
  return new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))
}

function title(value: string) { return value.replace(/_/g, ' ') }
/** A server status word in the reader's language, or the raw word for one not listed. */
function stateName(value: string) { return i18n.t(`admin.system.state.${value}`, { defaultValue: title(value) }) }

function Tone({ state }: { state: string }) {
  const healthy = ['ok', 'current', 'ready', 'running', 'complete', 'enabled'].includes(state)
  const caution = ['paused', 'stale', 'permission_required', 'query_timeout', 'sync_incomplete'].includes(state)
  const active = ['running', 'claimed', 'materializing', 'exporting', 'transcoding', 'uploading', 'verifying'].includes(state)
  const Icon = active ? Loader2 : healthy ? CheckCircle2 : caution ? AlertTriangle : Activity
  const color = healthy ? 'is-ok' : caution ? 'is-warn' : 'text-app-muted'
  return <span data-ops-active={active || undefined} className={`inline-flex items-center gap-1.5 text-xs font-medium ${color}`}><Icon aria-hidden className={`h-3.5 w-3.5 ${active ? 'ops-running-icon' : ''}`} />{stateName(state)}</span>
}

function Metric({ label, value, detail }: { label: string; value: string | number | undefined; detail?: string }) {
  return <div className="admin-figure"><b>{value ?? '—'}</b><span>{label}</span>{detail && <small>{detail}</small>}</div>
}

function Progress({ done, total }: { done: number; total: number }) {
  const percent = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  return <div className="mt-3"><div className="flex justify-between text-xs text-app-muted"><span>{done.toLocaleString(i18n.language)} / {total.toLocaleString(i18n.language)}</span><span>{percent}%</span></div><div className="mt-1 h-1.5 overflow-hidden rounded-full bg-app-panel-elevated"><div className="h-full bg-app-accent transition-[width] duration-500" style={{ width: `${percent}%` }} /></div></div>
}

const tabs = [
  { id: 'users', icon: Users },
  { id: 'invites', icon: Gift },
  { id: 'emails', icon: Mail },
  { id: 'clubs', icon: Building2 },
  { id: 'recap', icon: BarChart3 },
  { id: 'system', icon: Server },
] as const
type AdminTab = typeof tabs[number]['id']
// The phone list groups the same sections the tabs show from tablet up.
const groups: { labelKey: string; ids: AdminTab[] }[] = [
  { labelKey: 'admin.groups.people', ids: ['users', 'invites', 'emails'] },
  { labelKey: 'admin.groups.club', ids: ['clubs', 'recap'] },
  { labelKey: 'admin.groups.app', ids: ['system'] },
]

export default function Admin() {
  const { user } = useAuth()
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [search, setSearch] = useSearchParams()
  // The directory keeps its search in its own URL, so Back from an account restores it.
  const manage = useCallback((id: number) => navigate(`/admin/users/${id}`, { state: { fromDirectory: true } }), [navigate])
  const location = useLocation()
  const directoryChange = useCallback((query: string, status: string, offset: number) => {
    setSearch(previous => { const next = new URLSearchParams(previous); for (const [key, value] of Object.entries({ q: query, status: status === 'all' ? '' : status, offset: offset ? String(offset) : '' })) { if (value) next.set(key, value); else next.delete(key) }; return next }, { replace: true, state: location.state })
  }, [setSearch, location.state])
  const phone = usePhone()
  const chosen = tabs.find(item => item.id === search.get('tab'))?.id
  // Phones open on the list of sections; wider screens open on Users.
  const menu = phone && !chosen
  const tab = chosen ?? 'users'
  const recapMonth = /^\d{4}-(0[1-9]|1[0-2])$/.test(search.get('month') ?? '') ? search.get('month') : null
  const setRecapMonth = (month: string) => setSearch(previous => { const next = new URLSearchParams(previous); next.set('month', month); return next }, { replace: true, state: location.state })
  function setTab(value: AdminTab) {
    if (value === tab && !menu) return
    const next = new URLSearchParams(search)
    next.delete('club'); next.delete('part')
    if (value === 'users' && !phone) next.delete('tab')
    else next.set('tab', value)
    // A phone section is a screen you can go Back from; tabs replace.
    setSearch(next, phone ? { state: { ...location.state, fromAdmin: true } } : { replace: true, state: location.state })
  }
  // The open club and its section live in the URL, so Back returns to the club list.
  const clubId = Number.parseInt(search.get('club') ?? '', 10) || null
  const clubRoute: ClubRoute = {
    club: clubId,
    part: search.get('part'),
    open: id => {
      if (id === null && location.state?.fromClubs) return navigate(-1)
      const next = new URLSearchParams(search)
      next.delete('part')
      if (id === null) next.delete('club'); else next.set('club', String(id))
      setSearch(next, id === null ? { replace: true, state: location.state } : { state: { ...location.state, fromClubs: true } })
    },
    setPart: part => setSearch(previous => { const next = new URLSearchParams(previous); next.set('part', part); return next }, { replace: true, state: location.state }),
  }
  const [clubName, setClubName] = useState<string | null>(null)
  // An open club is its own screen at every width: its name is the title and the arrow returns to the clubs.
  const inClub = tab === 'clubs' && !!clubId && !menu
  const backToMenu = () => {
    if (inClub) return clubRoute.open(null)
    if (location.state?.fromAdmin) navigate(-1)
    else setSearch({}, { replace: true })
  }
  // On a phone each section is its own screen: moving between them moves focus to its title.
  const heading = useRef<HTMLHeadingElement>(null)
  const screen = menu ? 'menu' : `${tab}:${clubId ?? ''}`
  const firstScreen = useRef(true)
  useEffect(() => {
    if (firstScreen.current) { firstScreen.current = false; return }
    if (phone) heading.current?.focus({ preventScroll: true })
  }, [screen, phone])
  // How many emails wait for a go-ahead: on the phone list and on the Emails tab at every width.
  const [heldEmails, setHeldEmails] = useState<number | null>(null)
  useEffect(() => {
    // The Emails section reports its own count while it is open.
    if (tab === 'emails' && !menu) return
    let live = true
    listHeldEmails().then(page => { if (live) setHeldEmails(page.total) }).catch(() => {})
    return () => { live = false }
  }, [menu, tab])
  const [status, setStatus] = useState<OperationsStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const refreshSystem = useRef<(() => Promise<void>) | null>(null)

  async function refresh(signal?: AbortSignal, silent = false) {
    if (!silent) { setLoading(true); setError(null) }
    try {
      const next = await getOperationsStatus(signal)
      if (!signal?.aborted) { setStatus(next); setError(null) }
    }
    catch (reason) { if (!signal?.aborted && (reason as Error).name !== 'AbortError') setError(t('admin.system.loadError')) }
    finally { if (!signal?.aborted && !silent) setLoading(false) }
  }

  useEffect(() => {
    if (tab !== 'system' || menu) return
    const controller = new AbortController()
    let timeout: ReturnType<typeof window.setTimeout> | undefined
    let inFlight: Promise<void> | undefined
    function poll(silent = false): Promise<void> {
      if (controller.signal.aborted) return Promise.resolve()
      if (inFlight) return inFlight
      window.clearTimeout(timeout)
      inFlight = refresh(controller.signal, silent).finally(() => {
        inFlight = undefined
        if (!controller.signal.aborted) {
          timeout = window.setTimeout(() => { void poll(true) }, 15_000)
        }
      })
      return inFlight
    }
    refreshSystem.current = () => poll()
    void poll()
    return () => { refreshSystem.current = null; controller.abort(); window.clearTimeout(timeout) }
  }, [tab, menu])

  const primary = status?.agents.find((agent) => agent.agent_id === 'mac-media-01') ?? status?.agents[0]
  const storage = primary?.storage_status
  const active = status?.media.active_jobs ?? []
  const runningWorkflows = status?.workflows.filter((workflow) => workflow.status === 'running') ?? []

  const none = (text: string) => <p className="ws-empty">{text}</p>
  const s = (key: string, options?: Record<string, unknown>) => t(`admin.system.${key}`, options)

  return <div className="admin-page" data-tab={menu ? 'menu' : tab} data-detail={inClub || undefined}>
    <ConfirmHost />
    <header>
      <div className="workspace-title">
        {menu || (!phone && !inClub)
          ? <button type="button" className="ws-round admin-back" aria-label={t('account.title')}
            // Coming from Account, the arrow is Back; otherwise it replaces this entry, so Back never returns here.
            onClick={() => location.state?.fromAccount ? navigate(-1) : navigate('/account', { replace: true })}><ArrowLeft size={23} aria-hidden /></button>
          : <button type="button" className="ws-round admin-back" aria-label={inClub ? t('admin.backToClubs') : t('admin.backToAdmin')} onClick={backToMenu}><ArrowLeft size={23} aria-hidden /></button>}
        <h1 ref={heading} tabIndex={-1}>{inClub ? clubName ?? t('admin.tabs.clubs') : phone && !menu ? t(`admin.tabs.${tab}`) : t('admin.title')}</h1>
        <MobileShellActions />
      </div>
      {!phone && !inClub && <WorkspaceTabs label={t('admin.sections')} value={tab} onChange={setTab}
        items={tabs.map(item => ({ ...item, label: t(`admin.tabs.${item.id}`),
          ...(item.id === 'emails' && heldEmails ? { badge: heldEmails, badgeLabel: t('admin.emails.waiting', { count: heldEmails }) } : {}) }))} />}
    </header>

    {menu ? <nav className="pref-list admin-menu" aria-label={t('admin.sections')}>
      {groups.map(group => <Fragment key={group.labelKey}>
        <h2 className="ws-label">{t(group.labelKey)}</h2>
        {group.ids.map(id => {
          const Icon = tabs.find(item => item.id === id)!.icon
          return <button key={id} type="button" onClick={() => setTab(id)}>
            <Icon size={21} strokeWidth={1.8} aria-hidden />
            <span>{t(`admin.tabs.${id}`)}</span>
            {id === 'emails' && !!heldEmails && <small className="admin-badge" aria-label={t('admin.emails.waiting', { count: heldEmails })}>{heldEmails}</small>}
            <ChevronRight size={17} aria-hidden />
          </button>
        })}
      </Fragment>)}
    </nav> : <>
    {tab === 'users' && user?.features?.shared_sessions && <SignupReviews/>}
    {tab === 'users' ? (
      <AdminUsers onManage={manage} initialQuery={search.get('q') ?? ''} initialStatus={search.get('status') === 'disabled' ? 'disabled' : search.get('status') === 'active' ? 'active' : 'all'} initialOffset={Math.max(0, Number.parseInt(search.get('offset') ?? '', 10) || 0)} onDirectoryChange={directoryChange} />
    ) : tab === 'invites' ? (
      <AdminDiverInvites />
    ) : tab === 'clubs' ? (
      <AdminClubs route={clubRoute} onName={setClubName} />
    ) : tab === 'emails' ? (
      <HeldBatchEmails onCount={setHeldEmails} />
    ) : tab === 'recap' ? (
      <AdminRecap month={recapMonth} onMonth={setRecapMonth} />
    ) : (
    <>
    <div className="admin-head is-repeat">
      <div><h2>{s('title')}</h2>{status && <p className="ws-lede">{s('generated', { date: stamp(status.generated_at) })}</p>}</div>
      <button type="button" className="ws-btn is-icon" onClick={() => void refreshSystem.current?.()} disabled={loading} aria-label={t('admin.refresh')} title={t('admin.refresh')}><RefreshCw size={17} className={loading ? 'animate-spin' : ''} aria-hidden /></button>
    </div>

    {user?.features?.shared_sessions && <DiverIdStats />}

    {error && <p role="alert" className="ws-notice is-error">{error}</p>}
    {loading && !status && <SkeletonRows count={4} height={72} avatar={0} />}

    {status && <>
      <section aria-label={s('health')} className="admin-stats">
        <Metric label={s('application')} value={status.application.status === 'ok' ? s('healthy') : stateName(status.application.status)} detail={`${status.application.api_title} · v${status.application.api_version}`} />
        <Metric label={s('database')} value={status.dependencies.database === 'ok' ? s('connected') : stateName(status.dependencies.database)} />
        <Metric label={s('mediaActivity')} value={status.dependencies.active_media_jobs} detail={status.dependencies.active_media_jobs ? s('jobsLeased') : runningWorkflows.length ? s('awaitingLease') : s('noJobs')} />
        <Metric label={s('pdv')} value={status.application.personal_dive_value_enabled ? s('enabled') : s('disabled')} />
      </section>

      <section className="admin-block">
        <h2>{s('mediaNode')}</h2>
        {primary ? <>
          <div className="admin-stats">
            <div className="admin-figure"><b className="is-text">{primary.hostname}</b><span>{s('worker')}</span><small><Tone state={primary.heartbeat_state} /></small></div>
            <div className="admin-figure"><b className="is-text"><Tone state={primary.photos_access_status} /></b><span>{s('photos')}</span><small>{s('lastQuery', { date: stamp(primary.last_successful_photos_query_at) })}</small></div>
            <Metric label={s('leasing')} value={primary.leasing_enabled ? s('enabled') : s('disabled')} detail={primary.capabilities.join(' · ') || undefined} />
            <Metric label={s('freeSpace')} value={bytes(storage?.internal?.free_bytes ?? primary.internal_free_bytes)} detail={storage?.internal?.processing_stopped ? s('processingStopped') : storage?.internal?.historical_recall_paused ? s('recallPaused') : s('storageOpen')} />
          </div>
          {storage?.managed_sources && <dl className="admin-facts">
            <div><dt>{s('managed')}</dt><dd>{bytes(storage.managed_sources.total_bytes)} / {bytes(storage.managed_sources.quota_bytes)}</dd></div>
            <div><dt>{s('permanent')}</dt><dd>{bytes(storage.managed_sources.permanent_bytes)}</dd></div>
            <div><dt>{s('recent')}</dt><dd>{bytes(storage.managed_sources.recent_bytes)}</dd></div>
            <div><dt>{s('temporary')}</dt><dd>{bytes(storage.managed_sources.temporary_bytes)}</dd></div>
            <div><dt>{s('diagnostics')}</dt><dd>{bytes(storage.managed_sources.diagnostic_bytes)}</dd></div>
          </dl>}
        </> : none(s('noAgent'))}
      </section>

      <section className="admin-block">
        <h2>{s('activeWork')}</h2>
        {active.length ? <div>{active.map((job) => <div key={job.id} className="admin-item"><div className="flex items-center justify-between gap-3"><div><div className="font-medium text-app-text">{title(job.rendition)}</div><div className="mt-1 text-xs text-app-muted">#{job.id} · {job.claimed_by ?? s('unassigned')}</div></div><Tone state={job.status} /></div><Progress done={job.progress} total={100} /></div>)}</div>
          : runningWorkflows.length ? <p className="ws-lede"><Loader2 aria-hidden className="ops-running-icon mr-2 inline h-4 w-4 text-app-accent" />{s('workflowWaiting', { names: runningWorkflows.map((workflow) => workflow.target_rendition ? `${title(workflow.target_rendition)} ${workflow.label}` : workflow.label).join(' · ') })}</p>
          : none(s('noActive'))}
      </section>

      <section className="admin-block">
        <h2>{s('cache')}</h2>
        {status.media.cache.some((entry) => entry.status === 'ready')
          ? <div className="admin-stats">{status.media.cache.filter((entry) => entry.status === 'ready').map((entry) => <Metric key={`${entry.rendition}-${entry.status}`} label={title(entry.rendition)} value={entry.count.toLocaleString(i18n.language)} detail={bytes(entry.bytes)} />)}</div>
          : none(s('noCache'))}
        {Object.keys(status.media.jobs_by_status).length > 0 && <p className="admin-tags">{Object.entries(status.media.jobs_by_status).map(([key, count]) => <span key={key}><b>{count}</b> {stateName(key)}</span>)}</p>}
      </section>

      <section className="admin-block">
        <h2>{s('workflows')}</h2>
        {status.workflows.length ? <div className="admin-grid">{status.workflows.map((workflow) => <article key={`${workflow.kind}-${workflow.id}`} className="admin-item"><div className="flex items-start justify-between gap-3"><div><h3 className="font-medium text-app-text">{workflow.target_rendition ? `${title(workflow.target_rendition)} · ${workflow.label}` : workflow.label}</h3><p className="mt-1 text-xs text-app-muted">#{workflow.id} · {title(workflow.kind)}</p></div><Tone state={workflow.status} /></div><Progress done={workflow.completed_items} total={workflow.total_items} /><div className="mt-3 grid grid-cols-3 gap-2 text-xs text-app-muted"><span>{s('ready')} <b className="block text-sm text-app-text">{workflow.ready_items}</b></span><span>{s('unavailable')} <b className="block text-sm text-app-text">{workflow.unavailable_items}</b></span><span>{s('skipped')} <b className="block text-sm text-app-text">{workflow.skipped_items}</b></span></div>{workflow.pause_reason && <p className="mt-3 text-xs is-warn">{s('paused', { reason: title(workflow.pause_reason) })}</p>}</article>)}</div>
          : none(s('noWorkflows'))}
      </section>

      <section className="admin-block">
        <h2>{s('coverage')}</h2>
        <div className="admin-stats">
          <Metric label={s('codes')} value={status.representatives.codes.total} detail={s('fullyReady', { count: status.representatives.codes.fully_ready ?? 0 })} />
          <Metric label={s('partial')} value={status.representatives.codes.partially_ready} detail={s('zeroReady', { count: status.representatives.codes.zero_ready ?? 0 })} />
          <Metric label={s('readyAttempts')} value={status.representatives.representatives.ready} detail={s('replacements', { count: status.representatives.representatives.replacement_available ?? 0 })} />
          <Metric label={s('proxy')} value={status.representatives.renditions.proxy_ready} detail={s('posters', { count: status.representatives.renditions.poster_ready ?? 0 })} />
        </div>
      </section>
    </>}
    </>
    )}
    </>}
  </div>
}
