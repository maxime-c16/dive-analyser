import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { formatDistanceStrict } from 'date-fns'
import { Play, Search, Trophy, UserRound, Users, X } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { communityDirectory, searchMembers, getMemberDirectory, type MemberSummary, type MemberTotals } from '../services/communityApi'
import { appLocale } from '../utils/dateLocale'
import MemberAvatar from '../components/MemberAvatar'
import MediaThumbnail from '../components/MediaThumbnail'
import SkeletonRows from '../components/workspace/SkeletonRows'
import WorkspaceTabs from '../components/workspace/WorkspaceTabs'
import './workspace.css'
import ProfileMessageButton from '../components/messages/ProfileMessageButton'
import Leaderboard from '../components/community/Leaderboard'
import NewDivesRail, { RAIL_LIMIT, useNewestDives } from '../components/community/NewDivesRail'
import { MobileShellActions } from '../navigation/mobileShellActions'
import '../components/code-analysis/codeAnalysis.css'
import '../components/community/community.css'

const NEW_DIVE_DAYS = 7
const DAY_MS = 86_400_000


function mergeMembers(previous: MemberSummary[] | null, incoming: MemberSummary[]) {
  return Array.from(new Map([...(previous ?? []), ...incoming].map(member => [member.user_id, member])).values())
}

export default function Community() {
  const { t } = useTranslation()
  const { user } = useAuth()
  const [params, setParams] = useSearchParams()
  const search = useRef<HTMLInputElement>(null)
  const input = params.get('q') ?? ''
  const q = input.trim()
  const rankings = params.get('tab') === 'rankings'
  function changeSearch(value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set('q', value)
    else next.delete('q')
    setParams(next, { replace: true })
  }
  const [directory, setDirectory] = useState<MemberSummary[] | null>(() => communityDirectory.peek()?.items ?? null)
  const [directoryMore, setDirectoryMore] = useState<{ after: number | null; hasMore: boolean } | null>(null)
  const [totals, setTotals] = useState<MemberTotals | null>(() => communityDirectory.peek()?.totals ?? null)
  const [directoryLoadingMore, setDirectoryLoadingMore] = useState(false)
  const [results, setResults] = useState<MemberSummary[] | null>(null)
  const [searchAfter, setSearchAfter] = useState<number | null>(null)
  const [searchingMore, setSearchingMore] = useState(false)
  const [directoryError, setDirectoryError] = useState(false)
  const [searchError, setSearchError] = useState(false)
  const [retry, setRetry] = useState(0)
  const generation = useRef(0)

  const directoryGeneration = useRef(0)
  useEffect(() => {
    const controller = new AbortController()
    directoryGeneration.current += 1
    setDirectoryError(false)
    // A retry owns its paging controls even when an older page is still in flight.
    setDirectoryLoadingMore(false)
    // One bounded page replaces the former up-to-20-request sequential load
    // (discovery 2026-11-01, profil 6). Continuation stays explicit.
    if (retry || communityDirectory.peek()?.totals === null) communityDirectory.invalidate()
    communityDirectory.load().then(page => {
      if (controller.signal.aborted) return
      setDirectory(page.items)
      setDirectoryMore({ after: page.next_after ?? null, hasMore: page.has_more !== false && page.next_after != null })
      setTotals(page.totals ?? null)
    }).catch(() => { if (!controller.signal.aborted) setDirectoryError(true) })
    return () => { controller.abort(); setDirectoryMore(null) }
  }, [retry])

  async function moreDirectory() {
    if (!directoryMore?.after || directoryLoadingMore) return
    // A retry builds a fresh first page while this continuation is in
    // flight; only the owner of the current generation may write.
    const token = directoryGeneration.current
    setDirectoryLoadingMore(true); setDirectoryError(false)
    try {
      const page = await getMemberDirectory(directoryMore.after)
      if (token !== directoryGeneration.current) return
      if (page.items.length) setDirectory(previous => mergeMembers(previous, page.items))
      setDirectoryMore({ after: page.next_after ?? null, hasMore: page.has_more !== false && page.next_after != null })
      // An explicitly served `totals: null` means the aggregate is
      // UNAVAILABLE right now: the numbers previously displayed are stale,
      // not current — clear them so the banners fall back to count-free
      // (the old `?? totals` kept the stale counts). An omitted field
      // (older payload shape) leaves the displayed totals in place.
      if ('totals' in page) setTotals(page.totals ?? null)
    } catch { if (token === directoryGeneration.current) setDirectoryError(true) }
    finally { if (token === directoryGeneration.current) setDirectoryLoadingMore(false) }
  }

  useEffect(() => {
    setSearchError(false)
    if (!q || rankings) { setResults(null); setSearchAfter(null); return }
    const current = ++generation.current
    const controller = new AbortController()
    setResults(null); setSearchAfter(null); setSearchingMore(false)
    const timer = window.setTimeout(() => {
      searchMembers(q, undefined, controller.signal).then(page => { if (current === generation.current) { setResults(page.items); setSearchAfter(page.next_after) } })
        .catch(() => { if (!controller.signal.aborted) setSearchError(true) })
    }, 220)
    return () => { generation.current++; controller.abort(); window.clearTimeout(timer) }
  }, [q, rankings, retry])

  async function moreResults() {
    if (!q || searchAfter == null || searchingMore) return
    const current = generation.current
    setSearchingMore(true); setSearchError(false)
    try {
      const page = await searchMembers(q, searchAfter)
      if (current !== generation.current) return
      setResults(previous => mergeMembers(previous, page.items))
      setSearchAfter(page.next_after)
    } catch { if (current === generation.current) setSearchError(true) }
    finally { if (current === generation.current) setSearchingMore(false) }
  }

  const me = user?.user_id
  // Peers only: never you, never accounts bound to your own diver.
  const peers = useMemo(() => (directory ?? []).filter(member => member.user_id !== me && !member.linked), [directory, me])
  const excluded = useMemo(() => new Set((directory ?? []).filter(member => member.linked && member.user_id !== me).map(member => member.user_id)), [directory, me])
  const now = Date.now()
  const diveTime = (member: MemberSummary) => Date.parse(member.latest_dive_at ?? '') || 0
  // Divers with the newest dives come first: that is what there is to watch.
  const divers = peers.filter(member => (member.accessible_dive_count ?? 0) > 0).sort((a, b) => diveTime(b) - diveTime(a))
  // The ring means one thing: this member has dives you have not had a week to see.
  const fresh = peers.filter(member => diveTime(member) > 0 && now - diveTime(member) <= NEW_DIVE_DAYS * DAY_MS)
    .sort((a, b) => diveTime(b) - diveTime(a))
  // The page always opens on dives to watch: this week's when there are some, the latest otherwise.
  const railMembers = (fresh.length ? fresh : divers).slice(0, RAIL_LIMIT)
  const dives = useNewestDives(rankings ? [] : railMembers, me)
  const navigate = useNavigate()
  const others = peers.filter(member => !(member.accessible_dive_count ?? 0)).sort((a, b) => a.display_name.localeCompare(b.display_name))
  const ago = (iso: string, suffix = true) => {
    if (!Number.isFinite(Date.parse(iso))) return null
    return formatDistanceStrict(Math.min(now, Date.parse(iso)), now, { addSuffix: suffix, locale: appLocale() })
  }
  // Totals describe the whole directory. A page length is never a substitute.
  const remaining = totals ? totals.members - peers.length : 0
  const row = (member: MemberSummary) => {
    const dive = railMembers.includes(member) ? dives.dive(member) : null
    const ringed = fresh.includes(member)
    return <li key={member.user_id} className="cm-person">
      {/* One target per action: the photo and name open the profile, the poster plays the dive, the bubble writes. */}
      <Link to={`/users/${member.user_id}`} className="cm-row">
        <span className={ringed ? 'cm-ring' : undefined}><MemberAvatar member={member} size={ringed ? 46 : 52} /></span>
        <span className="cm-row-main">
          <b>{member.display_name}</b>
          <span className="sr-only">{', '}</span>
          {member.handle && <><span>@{member.handle}</span><span className="sr-only">{', '}</span></>}
          <span>{(member.accessible_dive_count ?? 0) > 0
            ? t('community.sharedDives', { count: member.accessible_dive_count })
            : t('community.noSharedDives')}{/* Beside a poster the rail already dates the dive. */}{!dive && member.latest_dive_at && diveTime(member) > 0 && <>
            {' · '}<time dateTime={member.latest_dive_at}>{t('community.latestDiveAgo', { time: ago(member.latest_dive_at) })}</time>
          </>}</span>
        </span>
      </Link>
      {dive && <button type="button" className="cm-row-clip" onClick={() => navigate(`/dives?clip=${dive.id}&scope=all`)}
        aria-label={t('community.watchDive', { name: member.display_name, code: dive.dive_code })}>
        <MediaThumbnail posterUrl={dive.poster_url} playbackUrl={dive.playback_url} />
        <Play size={14} fill="currentColor" aria-hidden />
      </button>}
      {member.user_id !== me && <ProfileMessageButton userId={member.user_id} iconOnly className="cm-write" recipient={member.display_name} />}
    </li>
  }
  const group = (id: 'divers' | 'others', label: string, members: MemberSummary[]) => {
    if (!members.length && !totals?.[id]) return null
    return <section className="cm-section" aria-labelledby={`cm-${id}`}>
      <h2 id={`cm-${id}`} className="cm-h2">{label}{totals && <> <span>{totals[id]}</span></>}</h2>
      <ul className="cm-list">{members.map(row)}</ul>
    </section>
  }
  const retryNotice = <p role="alert" className="ws-notice is-error">{t('community.error')} <button type="button" onClick={() => setRetry(value => value + 1)}>{t('common.retry')}</button></p>

  return <div className="ca cm-page">
    <header className="workspace-title">
      <h1>{t('community.title')}</h1>
      {user && <Link to={`/users/${user.user_id}`} className="ws-btn cm-mine" aria-label={t('community.myProfile')}>
        <UserRound size={18} aria-hidden /><span>{t('community.myProfile')}</span>
      </Link>}
      <MobileShellActions />
    </header>
    <WorkspaceTabs label={t('community.title')} value={rankings ? 'rankings' : 'members'}
      items={[{ id: 'members', label: t('community.members'), icon: Users }, { id: 'rankings', label: t('community.board.title'), icon: Trophy }]}
      onChange={tab => {
        // The member search stays with Members and comes back with it.
        const next = new URLSearchParams(params)
        // The chosen ranking and period come back with the Rankings tab.
        if (tab === 'rankings') next.set('tab', 'rankings')
        else next.delete('tab')
        // A tab is a place: Back returns to the one you came from.
        setParams(next)
      }} />
    {rankings
      // The server already leaves out accounts linked to your own diver, so
      // the board never waits for the member list.
      ? <Leaderboard excluded={excluded} me={me} />
      : <>
      <div className="ws-search">
        <Search size={19} aria-hidden />
        <input ref={search} type="search" aria-label={t('community.search')} maxLength={120} value={input}
          onChange={event => changeSearch(event.target.value)} placeholder={t('community.searchPlaceholder')} />
        {input && <button type="button" aria-label={t('community.clear')} onClick={() => {
          changeSearch('')
          search.current?.focus()
        }}><X size={18} aria-hidden /></button>}
      </div>
      {q ? <section className="cm-section" aria-labelledby="cm-results">
        <h2 id="cm-results" className="cm-h2">{t('community.results')}{results && <> <span>{results.length}{searchAfter != null && '+'}</span></>}</h2>
        {searchError && retryNotice}
        {results === null ? !searchError && <SkeletonRows count={4} /> : results.length ? <>
          <ul className="cm-list">{results.map(row)}</ul>
          {searchAfter != null && <button type="button" onClick={() => void moreResults()} disabled={searchingMore} className="ws-btn cm-more">{searchingMore ? t('common.loading') : t('community.more')}</button>}
        </> : <p className="ws-empty">{t('community.empty')}</p>}
      </section> : <>
        {directoryError && retryNotice}
        {directory === null ? !directoryError && <div role="status" aria-label={t('common.loading')}>
          {/* The page keeps its shape while loading: the rail first, then rows. */}
          <div className="cm-clips is-skel" aria-hidden="true">{[0, 1, 2, 3].map(i => <span key={i} className="cm-clip"><span className="cm-clip-tile is-loading" /></span>)}</div>
          <SkeletonRows count={5} />
        </div> : <>
          {railMembers.length > 0 && <section className="cm-section cm-fresh" aria-labelledby="cm-fresh">
            <h2 id="cm-fresh" className="cm-h2">{t(fresh.length ? 'community.newDives' : 'community.latestDives')}{fresh.length > 0 && <> <span>{railMembers.length}</span></>}</h2>
            <NewDivesRail members={railMembers} dives={dives} ago={iso => ago(iso, false)} />
          </section>}
          {group('divers', t('community.divers'), divers)}
          {group('others', t('community.otherMembers'), others)}
          {!peers.length && !directoryMore?.hasMore && !directoryError && <p className="ws-empty">{t('community.noMembers')}</p>}
          {directoryMore?.hasMore && <button type="button" className="ws-btn cm-more" onClick={() => void moreDirectory()} disabled={directoryLoadingMore}>
            {directoryLoadingMore ? t('common.loading') : remaining > 0 ? t('community.remaining', { count: remaining }) : t('community.more')}
          </button>}
        </>}
      </>}
    </>}
  </div>
}
