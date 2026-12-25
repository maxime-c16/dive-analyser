import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { format, parseISO } from 'date-fns'
import { diveTime } from '../utils/diveTime'
import { Activity, ArrowLeft, BadgeCheck, Grid3x3, Hash, Heart, Layers, MessageCircle, Settings, TrendingUp } from 'lucide-react'
import {
  getUserProfile,
  getUserActivity,
  type MemberProfile as MemberProfileData,
  type ActivityItem,
} from '../services/activityApi'
import { getMemberCodes } from '../services/communityApi'
import MemberAvatar from '../components/MemberAvatar'
import MemberLink from '../components/activity/MemberLink'
import ProfileDiveGrid from '../components/ProfileDiveGrid'
import ProfileMoments from '../components/ProfileMoments'
import ProfileMessageButton from '../components/messages/ProfileMessageButton'
import { useAuth } from '../contexts/AuthContext'
import ProfileEditor from '../components/ProfileEditor'
import AchievementsPanel from '../components/achievements/AchievementsPanel'
import CodeCards, { type CodeSort } from '../components/code-analysis/CodeCards'
import PageLoading from '../components/PageLoading'
import { MobileShellActions } from '../navigation/mobileShellActions'
import { appLocale } from '../utils/dateLocale'
import type { CodeSummary } from '../services/codeSummariesApi'
import '../components/code-analysis/codeAnalysis.css'
import '../components/community/community.css'
import { canGoBackInApp } from '../utils/historyBack'

const PAGE_SIZE = 30
/** Compact age for a stat tile: "3 h", "18 j", "2 mois", "1 an". */
/** Time since `iso` as a number and a short unit, so the number lines up with the other KPIs. */
function shortAgo(iso: string, t: (key: string, options?: Record<string, unknown>) => string) {
  const hours = (Date.now() - diveTime(iso).getTime()) / 3_600_000
  const days = Math.round(hours / 24)
  const [count, unit] = hours < 24 ? [Math.max(1, Math.round(hours)), 'hours'] : days < 45 ? [days, 'days'] : days < 365 ? [Math.round(days / 30), 'months'] : [Math.round(days / 365), 'years']
  return { count, unit: t(`profile.ago.${unit}`, { count }) }
}
const PROFILE_TABS = ['dives', 'codes', 'activity', 'achievements'] as const
type ProfileTab = (typeof PROFILE_TABS)[number]
type MemberCodes = Awaited<ReturnType<typeof getMemberCodes>>

const TAB_ICONS = { dives: Grid3x3, codes: Hash, activity: Activity, achievements: BadgeCheck } as const
const ACTIVITY_ICONS = { dive_like: Heart, comment: MessageCircle, comment_like: Heart } as const

/** Day-grouped feed of the member's likes and comments, with real avatars. */
function ActivityTimeline({ items }: { items: ActivityItem[] }) {
  const { t } = useTranslation()
  const groups = new Map<string, ActivityItem[]>()
  for (const item of items) {
    const key = item.created_at ? new Date(item.created_at).toDateString() : '—'
    groups.set(key, [...(groups.get(key) ?? []), item])
  }
  const label = (key: string) => {
    if (key === '—') return ''
    if (key === new Date().toDateString()) return t('profile.today')
    if (key === new Date(Date.now() - 86_400_000).toDateString()) return t('profile.yesterday')
    return format(new Date(key), 'EEEE d MMMM', { locale: appLocale() })
  }
  return <ol className="cm-timeline">
    {[...groups.entries()].map(([day, rows], groupIndex) => <li key={day} className="cm-day ca-pop" style={{ '--i': groupIndex } as CSSProperties}>
      <p>{label(day)}</p>
      {rows.map(item => {
        const Icon = ACTIVITY_ICONS[item.kind] ?? Heart
        return <div key={item.key} className="cm-event">
          <MemberAvatar member={item.actor} size={36} />
          <div className="cm-event-body">
            <span className="cm-event-icon" aria-hidden="true"><Icon size={11} /></span>
            {item.actor.user_id ? <MemberLink userId={item.actor.user_id} className="font-semibold">{item.actor.display_name}</MemberLink> : <b>{item.actor.display_name}</b>}
            {' '}{t(`profile.trail.${item.kind}`)}{' '}
            <Link to={`/dives?clip=${item.dive.id}&scope=all`}>{item.dive.dive_code}{item.dive.height ? ` · ${item.dive.height}` : ''}{item.dive.diver_name ? ` · ${item.dive.diver_name}` : ''}</Link>
            {item.comment?.body && <blockquote>{item.comment.body}</blockquote>}
          </div>
          <time dateTime={item.created_at ?? undefined}>{item.created_at ? format(new Date(item.created_at), 'HH:mm') : ''}</time>
        </div>
      })}
    </li>)}
  </ol>
}

export default function MemberProfile() {
  const { user } = useAuth()
  const { userId } = useParams()
  // A retry's late answer must not land on another member's profile.
  const currentUserId = useRef(userId)
  currentUserId.current = userId
  const { t, i18n } = useTranslation()
  const navigate = useNavigate()
  const location = useLocation()
  const [searchParams, setSearchParams] = useSearchParams()
  const tab: ProfileTab = PROFILE_TABS.find(value => value === searchParams.get('tab')) ?? 'dives'
  const setTab = (next: ProfileTab) => setSearchParams(next === 'dives' ? {} : { tab: next }, { replace: true, preventScrollReset: true, state: location.state })
  // Back returns to the page this profile was opened from (Community, a
  // message, a clip…); a deep link or a tab-bar restore goes to Community.
  const backInApp = canGoBackInApp(location.state)
  // Tabs only change the URL query: panels stay mounted once opened, so switching back is instant.
  const [visited, setVisited] = useState<{ user?: string; tabs: Set<ProfileTab> }>(() => ({ user: userId, tabs: new Set([tab]) }))
  useEffect(() => setVisited(previous => previous.user === userId ? (previous.tabs.has(tab) ? previous : { user: userId, tabs: new Set(previous.tabs).add(tab) }) : { user: userId, tabs: new Set([tab]) }), [userId, tab])
  const opened = visited.user === userId ? visited.tabs : new Set([tab])
  const [editing, setEditing] = useState(false)
  // Account links here with ?edit=1. Use it once: Back or a reload must not reopen the editor.
  useEffect(() => {
    const edit = searchParams.get('edit') === '1'
    setEditing(edit)
    if (edit) setTab(tab)
  }, [userId])
  const [shared, setShared] = useState<false | 'copied' | 'failed'>(false)
  useEffect(() => {
    if (!shared) return
    const timer = setTimeout(() => setShared(false), 2000)
    return () => clearTimeout(timer)
  }, [shared])
  const shareProfile = async () => {
    const url = `${window.location.origin}/users/${userId}`
    try {
      if (navigator.share) await navigator.share({ url })
      else { await navigator.clipboard.writeText(url); setShared('copied') }
    } catch (error) {
      // Closing the share sheet is not a failure; a refused copy is.
      if (!(error instanceof DOMException && error.name === 'AbortError')) setShared('failed')
    }
  }
  const [retry, setRetry] = useState(0)
  const [profile, setProfile] = useState<MemberProfileData | null>(null)
  const [codes, setCodes] = useState<MemberCodes | null>(null)
  const [codesFailed, setCodesFailed] = useState(false)
  // First codes answer (or failure) for this member: the header waits for it.
  const [codesSettled, setCodesSettled] = useState(false)
  const loadCodes = (id: number, alive: () => boolean) => {
    setCodesFailed(false)
    getMemberCodes(id)
      .then(result => { if (alive()) setCodes(result) }).catch(() => { if (alive()) setCodesFailed(true) })
      .finally(() => { if (alive()) setCodesSettled(true) })
  }
  const [codeSort, setCodeSort] = useState<CodeSort>('recent')
  const [notFound, setNotFound] = useState(false)
  const [items, setItems] = useState<ActivityItem[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!userId) return
    let alive = true
    setProfile(null); setCodes(null); setCodesFailed(false); setCodesSettled(false); setNotFound(false); setError('')
    setItems([]); setCursor(null); setLoaded(false)
    // Counts and the training card come from the codes: fetch them alongside
    // the profile so the header appears whole instead of growing afterwards.
    loadCodes(Number(userId), () => alive)
    getUserProfile(Number(userId))
      .then(data => {
        if (!alive) return
        setProfile(data)
        return getUserActivity(Number(userId), { limit: PAGE_SIZE })
      })
      .then(page => {
        if (!alive || !page) return
        setItems(page.items); setCursor(page.next_before); setLoaded(true)
      })
      .catch((err: Error & { status?: number }) => {
        if (!alive) return
        if (err.status === 404) setNotFound(true)
        else setError(t('profile.errorLoad'))
        setLoaded(true)
      })
    return () => { alive = false }
  }, [userId, t, retry])

  const loadOlder = () => {
    if (!cursor || loadingMore || !userId) return
    setLoadingMore(true)
    getUserActivity(Number(userId), { before: cursor, limit: PAGE_SIZE })
      .then(page => { setItems(previous => [...previous, ...page.items]); setCursor(page.next_before) })
      .catch(() => setError(t('account.activity.errorLoad')))
      .finally(() => setLoadingMore(false))
  }

  const analysable = useMemo<CodeSummary[]>(() => (codes?.codes ?? []).filter(code => code.analytics), [codes])
  const weeks = codes?.activity?.weeks ?? []

  if (notFound) return <div className="ca cm-profile"><div className="ca-note">{t('profile.notFoundTitle')} <Link className="ca-btn" to="/community">{t('community.back')}</Link></div></div>
  if (!profile) {
    if (error) return <p role="alert" className="ws-notice is-error">{error} <button type="button" onClick={() => setRetry(value => value + 1)}>{t('common.retry')}</button></p>
    return <PageLoading />
  }
  // Wait for the codes too (a failure doesn't block): the counts and the
  // training card would otherwise pop in and push the page down.
  if (!codesSettled) return <PageLoading />

  // A diver binding that only repeats the member's own name adds nothing.
  const own = new Set([profile.display_name, profile.handle ?? ''].map(value => value.trim().toLowerCase()))
  const otherDivers = profile.divers.filter(diver => !own.has(diver.display_name.trim().toLowerCase()))
  const diverId = profile.is_self ? undefined : profile.divers[0]?.diver_id
  const totals = codes?.totals
  const last = totals?.last_attempt_at ? shortAgo(totals.last_attempt_at, t) : null

  const lastFour = weeks.slice(-4).reduce((sum, week) => sum + week.attempt_count, 0)
  const recentWeeks = weeks.slice(-16)
  const recentMax = Math.max(1, ...recentWeeks.map(week => week.attempt_count))
  const number = (value: number) => value.toLocaleString(i18n.language)
  const facts = [
    profile.joined_at ? t('profile.memberSince', { date: format(parseISO(profile.joined_at), 'MMMM yyyy', { locale: appLocale() }) }) : null,
    otherDivers.length > 0 ? `${t('profile.diverOf')} ${otherDivers.map(diver => diver.display_name === diver.display_name.toUpperCase() ? diver.display_name.toLowerCase().replace(/(^|[\s'-])\p{L}/gu, letter => letter.toUpperCase()) : diver.display_name).join(', ')}` : null,
  ].filter(Boolean) as string[]

  // Laid out like an Instagram profile: handle on top, the face and three
  // counts, the bio, a dashboard card (our weekly training), three equal
  // buttons, then icon tabs over an edge-to-edge grid.
  return <div className="ca cm-profile cm-ig ca-arrive">
    <div className="cm-ig-top lg:hidden">
      <Link to="/community" className="cm-ig-round" aria-label={backInApp ? t('common.back') : t('community.back')}
        onClick={event => { if (backInApp && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) { event.preventDefault(); navigate(-1) } }}><ArrowLeft size={22} aria-hidden="true" /></Link>
      <p className="cm-ig-handle">{profile.handle ?? profile.display_name}</p>
      <MobileShellActions />
    </div>

    <header className="cm-ig-hero">
      <MemberAvatar member={profile} size={88} />
      <div className="cm-ig-id">
        <h1>{profile.display_name}</h1>
        {totals && totals.attempt_count > 0 && <dl className="cm-ig-counts" aria-label={t('profile.stats')}>
          <div><dt>{t('profile.counts.dives', { count: totals.attempt_count })}</dt><dd>{number(totals.attempt_count)}</dd></div>
          <div><dt>{t('profile.counts.codes', { count: codes!.codes.length })}</dt><dd>{number(codes!.codes.length)}</dd></div>
          <div><dt>{t('profile.counts.sessions', { count: totals.session_count })}</dt><dd>{number(totals.session_count)}</dd></div>
        </dl>}
      </div>
    </header>
    <div className="cm-ig-bio">
      {profile.handle && <p className="cm-hero-handle">@{profile.handle}</p>}
      {profile.bio && <p className="cm-hero-bio">{profile.bio}</p>}
      {facts.length > 0 && <p className="cm-ig-facts">{facts.join(' · ')}</p>}
    </div>

    {totals && totals.attempt_count > 0 && <section className="cm-ig-card" aria-label={t('profile.training')}>
      <div>
        <h2>{t('profile.training')}{last && <span> · {t('profile.agoFormat', { count: last.count, unit: last.unit })}</span>}</h2>
        <p><TrendingUp size={14} aria-hidden="true" />{t('profile.lastFourWeeks', { count: lastFour })}</p>
      </div>
      {recentWeeks.length > 0 && <div className="cm-weeks" role="img" aria-label={t('profile.weeksAria', { count: recentWeeks.length, values: recentWeeks.map(week => week.attempt_count).join(', ') })}>
        {recentWeeks.map((week, index) => <i key={week.start} className={week.attempt_count ? '' : 'is-empty'} title={`${week.start} · ${week.attempt_count}`}
          style={{ height: `${Math.max(6, (week.attempt_count / recentMax) * 100)}%`, '--i': index } as CSSProperties} />)}
      </div>}
    </section>}

    <div className="cm-ig-actions">
      {profile.is_self
        ? <>
            <button type="button" className="cm-ig-btn" onClick={() => setEditing(value => !value)} aria-expanded={editing}>{t('community.edit')}</button>
          </>
        : <ProfileMessageButton userId={profile.user_id} className="cm-ig-btn is-primary" />}
      <button type="button" className="cm-ig-btn" onClick={() => void shareProfile()}>{shared === 'copied' ? t('profile.linkCopied') : shared === 'failed' ? t('profile.shareFailed') : t('profile.share')}</button>
      {/* The button's text changes for a moment; screen readers hear it here. */}
      <span role="status" className="sr-only">{shared === 'copied' ? t('profile.linkCopied') : shared === 'failed' ? t('profile.shareFailed') : ''}</span>
      {profile.is_self && <Link to="/account" className="cm-ig-btn is-icon" aria-label={t('settings.title')} title={t('settings.title')}><Settings size={18} aria-hidden /></Link>}
      {profile.is_self
        ? <Link to="/series" className="cm-ig-btn is-icon" aria-label={t('series.mySeries')} title={t('series.mySeries')}><Layers size={18} aria-hidden="true" /></Link>
        : user?.is_admin && <ProfileMessageButton userId={profile.user_id} className="cm-ig-btn is-icon" official iconOnly />}
    </div>
    {editing && profile.is_self && <ProfileEditor profile={profile} onChange={identity => setProfile(previous => previous ? { ...previous, ...identity } : previous)} onClose={() => setEditing(false)} />}

    <div className="cm-ig-tabs" role="tablist" aria-label={t('community.profileSections')} onKeyDown={event => {
      const index = PROFILE_TABS.indexOf(tab)
      const next = event.key === 'ArrowRight' ? (index + 1) % PROFILE_TABS.length
        : event.key === 'ArrowLeft' ? (index - 1 + PROFILE_TABS.length) % PROFILE_TABS.length
        : event.key === 'Home' ? 0 : event.key === 'End' ? PROFILE_TABS.length - 1 : -1
      if (next < 0) return
      event.preventDefault()
      setTab(PROFILE_TABS[next])
      event.currentTarget.querySelectorAll<HTMLButtonElement>('[role=tab]')[next]?.focus()
    }}>
      {PROFILE_TABS.map(value => {
        const Icon = TAB_ICONS[value]
        return <button key={value} type="button" role="tab" id={`profile-tab-${value}`} aria-selected={value === tab} aria-controls={`profile-panel-${value}`} tabIndex={value === tab ? 0 : -1} aria-label={t(`community.${value}`)} title={t(`community.${value}`)} onClick={() => setTab(value)}>
          <Icon size={24} strokeWidth={value === tab ? 2.25 : 1.75} aria-hidden="true" />
        </button>
      })}
    </div>

    {/* Every panel exists (tabs point at it); its content loads on first visit. */}
    {PROFILE_TABS.map(key => <div key={key} id={`profile-panel-${key}`} className="cm-tabpanel" role="tabpanel" aria-labelledby={`profile-tab-${key}`} hidden={key !== tab}>{(key === tab || opened.has(key)) && <>
      {key === 'dives' && <>
        <ProfileMoments key={`moments-${profile.user_id}`} userId={profile.user_id} />
        <ProfileDiveGrid key={profile.user_id} userId={profile.user_id} />
      </>}
      {key === 'codes' && (codes === null ? codesFailed
          ? <p role="alert" className="ws-notice is-error">{t('profile.codesError')} <button type="button" onClick={() => loadCodes(profile.user_id, () => currentUserId.current === String(profile.user_id))}>{t('common.retry')}</button></p>
          : <div className="ca-skeleton" style={{ height: 240 }} />
        : analysable.length ? <CodeCards codes={analysable} sort={codeSort} onSort={setCodeSort} diverId={diverId}
            onOpenClip={id => navigate(`/dives?clip=${id}&scope=all`)} />
        : <p className="ws-empty">{t('community.noDives')}</p>)}
      {key === 'activity' && <section className="ca-panel">
        {error && items.length === 0 ? <p role="alert" className="ws-notice is-error">{error}</p>
          : !loaded && items.length === 0 ? <PageLoading message={t('account.activity.loading')} />
          : items.length === 0 ? <p className="ws-empty">{t('profile.emptyActivity')}</p>
          : <>
              <ActivityTimeline items={items} />
              {cursor && <button type="button" className="ca-pill cm-more" onClick={loadOlder} disabled={loadingMore}>{loadingMore ? t('account.activity.loading') : t('account.activity.loadOlder')}</button>}
            </>}
      </section>}
      {key === 'achievements' && <AchievementsPanel key={profile.user_id} userId={profile.user_id} isSelf={profile.is_self} />}
    </>}</div>)}
  </div>
}
