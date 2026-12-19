import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Play } from 'lucide-react'
import MemberAvatar from '../MemberAvatar'
import MediaThumbnail from '../MediaThumbnail'
import { useNewestDives } from './NewDivesRail'
import SkeletonRows from '../workspace/SkeletonRows'
import { Segmented } from '../code-analysis/parts'
import { getLeaderboard, type Leaderboard as Board, type LeaderboardMember, type LeaderboardPeriod } from '../../services/communityApi'
import { fmtScore } from '../../utils/codeStats'

const CATEGORIES = [
  { key: 'active', value: (m: LeaderboardMember) => m.attempts },
  { key: 'streak', value: (m: LeaderboardMember) => m.streak_weeks },
  { key: 'progress', value: (m: LeaderboardMember) => m.delta ?? 0 },
  { key: 'explorer', value: (m: LeaderboardMember) => m.codes },
] as const
type Category = (typeof CATEGORIES)[number]['key']

/**
 * Community rankings for the week or the month: the top ten in rank order,
 * the first three set larger. You are always shown, highlighted, even outside
 * the top. Accounts bound to your own diver are left out.
 */
export default function Leaderboard({ excluded, me }: { excluded: Set<number>; me?: number }) {
  const { t, i18n } = useTranslation()
  const [params, setParams] = useSearchParams()
  const period: LeaderboardPeriod = params.get('period') === 'month' ? 'month' : 'week'
  const category: Category = CATEGORIES.find(item => item.key === params.get('rank'))?.key ?? 'active'
  function choose(key: 'period' | 'rank', value: string) {
    setParams(previous => {
      const next = new URLSearchParams(previous)
      next.set(key, value)
      return next
    }, { replace: true })
  }
  const navigate = useNavigate()
  const [board, setBoard] = useState<Board | null>(null)
  // A new period loads over the one on screen: the board dims, it does not blank.
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(false)
  const [retry, setRetry] = useState(0)
  // Said out loud when an empty week opened on the month instead.
  const [weekEmpty, setWeekEmpty] = useState(false)
  useEffect(() => {
    let live = true
    setError(false)
    setLoading(true)
    const controller = new AbortController()
    const deadline = window.setTimeout(() => controller.abort(), 12_000)
    getLeaderboard(period, controller.signal).then(data => {
      if (!live) return
      // An empty week opens on the month instead of an empty podium (first load only).
      if (!params.has('period') && period === 'week' && !data.members.some(member => member.attempts > 0 && !excluded.has(member.user_id))) { setWeekEmpty(true); choose('period', 'month'); return }
      setBoard(data)
      setLoading(false)
    }).catch(() => { if (live) { setError(true); setBoard(null) } }).finally(() => window.clearTimeout(deadline))
    return () => { live = false; window.clearTimeout(deadline); controller.abort() }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [period, retry])

  const spec = CATEGORIES.find(item => item.key === category)!
  const ranked = useMemo(() => (board?.members ?? [])
    // The viewer stays visible (highlighted below the top 10) even with a zero score.
    .filter(member => !excluded.has(member.user_id) && (spec.value(member) > 0 || member.user_id === me))
    .sort((a, b) => spec.value(b) - spec.value(a) || b.attempts - a.attempts), [board, excluded, me, spec])
  const scored = ranked.filter(member => spec.value(member) > 0)
  const top = scored.slice(0, 10)
  // Three or more results stand on a podium; fewer stay a plain list.
  const podium = top.length >= 3 ? top.slice(0, 3) : []
  const list = top.slice(podium.length)
  // Equal results share a place: one more than the number of members ahead.
  const place = (member: LeaderboardMember) => 1 + scored.filter(other => spec.value(other) > spec.value(member)).length
  // The winner stands in the middle only when the three places are distinct.
  const stepped = podium.length === 3 && place(podium[1]) === 2 && place(podium[2]) === 3
  // Each leader's newest dive is their podium tile: the poster plays it.
  const dives = useNewestDives(podium, me)
  const own = me != null ? ranked.find(member => member.user_id === me) : undefined
  const ownOutside = own && !top.includes(own) ? own : undefined
  const max = scored.length ? spec.value(scored[0]) : 1
  // Bars compare results; when every result is the same they say nothing.
  const bars = top.length > 1 && spec.value(top[0]) !== spec.value(top[top.length - 1])
  const figure = (member: LeaderboardMember) => category === 'progress' ? `${spec.value(member) > 0 ? '+' : ''}${fmtScore(spec.value(member))}` : String(spec.value(member))
  const word = (member: LeaderboardMember) => t(`community.board.word.${category}`, { count: spec.value(member) })
  const label = (member: LeaderboardMember) => t(`community.board.unit.${category}`, { count: spec.value(member), value: figure(member) })
  const replay = `${board?.period ?? period}-${category}-${board?.end ?? ''}`
  const day = (iso: string) => {
    const text = new Date(iso).toLocaleDateString(i18n.language, { day: 'numeric', month: 'short', timeZone: 'UTC' })
    // French writes the first of the month "1er".
    return i18n.language.startsWith('fr') ? text.replace(/^1 /, '1er ') : text
  }
  const row = (member: LeaderboardMember, rank: number | null) => <RankRow key={member.user_id} rank={rank} member={member} me={me} bar={bars && rank !== null}
    share={max > 0 ? Math.max(0, spec.value(member)) / max : 0} figure={spec.value(member) > 0 ? figure(member) : '—'} word={spec.value(member) > 0 ? word(member) : ''}
    label={spec.value(member) > 0 ? label(member) : t('community.board.unranked')} />

  return <section className="cm-board" aria-labelledby="cm-board">
    <h2 className="sr-only" id="cm-board">{t('community.board.title')}</h2>
    <div className="cm-board-controls">
      <div className="ws-chips" role="group" aria-label={t('community.board.categoryAria')}>
        {CATEGORIES.map(({ key }) => <button key={key} type="button" className="ws-chip" aria-pressed={category === key} onClick={() => choose('rank', key)}>{t(`community.board.${key}`)}</button>)}
      </div>
      <div className="cm-board-period">
        {board && <b>{day(board.start)} – {day(board.end)}</b>}
        <Segmented label={t('community.board.periodAria')} value={period} onChange={value => { setWeekEmpty(false); choose('period', value) }}
          options={[['week', t('community.board.week')], ['month', t('community.board.month')]] as const} />
      </div>
    </div>
    <p className="cm-board-hint">{t(`community.board.hint.${category}`)}</p>
    {weekEmpty && period === 'month' && <p className="ws-notice" role="status">{t('community.board.weekEmpty')}</p>}
    {error ? <p className="ws-notice is-error" role="alert">{t('community.board.error')} <button type="button" onClick={() => setRetry(n => n + 1)}>{t('common.retry')}</button></p>
      : !board ? <div className="cm-board-body">
        <ul className="cm-podium is-skel" aria-hidden="true"><li><i /></li><li><i /></li><li><i /></li></ul>
        <div className="cm-ranks"><SkeletonRows count={6} height={64} avatar={44} /></div>
      </div>
      : !ranked.length ? <p className="ws-empty">{t(`community.board.empty.${category}`)}</p>
      : <div key={replay} className={`cm-board-body${podium.length && list.length ? '' : ' is-single'}${loading ? ' is-loading' : ''}`} aria-busy={loading || undefined}>
        {loading && <p className="sr-only" role="status">{t('common.loading')}</p>}
        {!top.length && <p className="ws-empty">{t(`community.board.empty.${category}`)}</p>}
        {/* With three distinct places the winner stands in the middle, and the list is read in the order shown. */}
        {podium.length > 0 && <ul className={`cm-podium${stepped ? ' is-stepped' : ''}`} aria-label={t('community.board.podium')}>
          {(stepped ? [1, 0, 2] : [0, 1, 2]).map(index => {
            const member = podium[index]
            const rank = place(member)
            const dive = dives.dive(member)
            const medal = <>
              <span className="cm-podium-n" aria-hidden="true">{rank}</span>
              <span className="cm-podium-score" aria-hidden="true"><b>{figure(member)}</b> {word(member)}</span>
              {member.user_id === me && <em aria-hidden="true">{t('community.you')}</em>}
            </>
            return <li key={member.user_id} className={`is-p${rank}${member.user_id === me ? ' is-me' : ''}`}>
              {dive
                ? <button type="button" className="cm-clip-tile cm-podium-tile" onClick={() => navigate(`/dives?clip=${dive.id}&scope=all`)}
                    aria-label={t('community.watchDive', { name: member.display_name, code: dive.dive_code })}>
                    <span className="cm-clip-under" aria-hidden="true"><MemberAvatar member={member} size={56} /></span>
                    <MediaThumbnail posterUrl={dive.poster_url} playbackUrl={dive.playback_url} />
                    <span className="cm-podium-play" aria-hidden="true"><Play size={12} fill="currentColor" /></span>
                    {medal}
                  </button>
                // No dive to show (or not loaded yet): the photo stands in, and nothing pretends to play.
                : <span className={`cm-clip-tile cm-podium-tile is-photo${dive === undefined && !dives.failed(member) ? ' is-loading' : ''}`}>
                    <span className="cm-clip-under" aria-hidden="true"><MemberAvatar member={member} size={56} /></span>
                    {medal}
                  </span>}
              <Link to={`/users/${member.user_id}`} className="cm-podium-who">
                <span className="sr-only">{t('community.board.place', { rank })}</span>
                <span className="cm-podium-name">{member.display_name}</span>
                {member.user_id === me && <span className="sr-only">{`, ${t('community.you')}`}</span>}
                <span className="sr-only">{`, ${label(member)}`}</span>
              </Link>
            </li> })}
        </ul>}
        {list.length > 0 && <ol className="cm-ranks" aria-label={t(`community.board.${category}`)}>
          {list.map(member => row(member, place(member)))}
        </ol>}
        {/* The server sends each ranking's leaders plus you, so a place outside them is not known here. */}
        {own && (ownOutside || (podium.length > 0 && list.length > 0)) && <div className={`cm-rank-own${ownOutside ? '' : ' is-inside'}`}>
          <h3 className="ws-label">{t('community.board.yourResult')}</h3>
          <ul className="cm-ranks">{row(own, ownOutside ? null : place(own))}</ul>
        </div>}
      </div>}
  </section>
}

function RankRow({ rank, member, me, share, bar, figure, word, label }: { rank: number | null; member: LeaderboardMember; me?: number; share: number; bar: boolean; figure: string; word: string; label: string }) {
  const { t } = useTranslation()
  const mine = member.user_id === me
  return <li className={`cm-rank${mine ? ' is-me' : ''}${bar ? '' : ' no-bar'}`}>
    <Link to={`/users/${member.user_id}`}>
      <span className="cm-rank-n">{rank ?? <span aria-hidden="true">–</span>}</span>
      <MemberAvatar member={member} size={44} />
      <span className="cm-rank-name"><span>{member.display_name}</span>{mine && <em>{t('community.you')}</em>}</span>
      {bar && <span className="cm-rank-bar" aria-hidden="true"><i style={{ width: `${Math.max(share ? 4 : 0, share * 100)}%` }} /></span>}
      <span className="cm-rank-value"><span aria-hidden="true">{figure}</span>{word && <small aria-hidden="true">{word}</small>}<span className="sr-only">{label}</span></span>
    </Link>
  </li>
}
