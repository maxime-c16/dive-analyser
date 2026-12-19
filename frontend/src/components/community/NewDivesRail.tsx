import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ChevronLeft, ChevronRight, Play, RotateCw } from 'lucide-react'
import MemberAvatar from '../MemberAvatar'
import MediaThumbnail from '../MediaThumbnail'
import { getProfileDives, type MemberSummary, type ProfileDive } from '../../services/communityApi'

/** The rail offers at most this many dives; its heading counts the same number. */
export const RAIL_LIMIT = 10
// The newest dive per member as this viewer may see it, kept for the visit: coming back
// from the player does not refetch. `null` is a member with no dive to show; a failed
// request is not kept, so it can be tried again.
const newest = new Map<string, ProfileDive | null>()
type Who = Pick<MemberSummary, 'user_id'> & { latest_dive_at?: string | null }
const keyOf = (viewer: number | undefined, member: Who) => `${viewer}:${member.user_id}:${member.latest_dive_at}`

/** Newest dives of the given members, loaded three at a time. */
export function useNewestDives(members: Who[], viewer?: number) {
  const [, setTick] = useState(0)
  const [failed, setFailed] = useState<Set<string>>(new Set())
  const [attempt, setAttempt] = useState(0)
  const keys = members.map(member => keyOf(viewer, member)).join('|')
  useEffect(() => {
    let live = true
    const queue = members.filter(member => !newest.has(keyOf(viewer, member)))
    const next = (): Promise<void> => {
      const member = queue.shift()
      if (!member || !live) return Promise.resolve()
      const key = keyOf(viewer, member)
      return getProfileDives(member.user_id, undefined, 1)
        .then(page => {
          const dive = page.items?.[0]
          newest.set(key, dive && typeof dive.id === 'number' && dive.dive_code ? dive : null)
          if (live) setFailed(previous => { if (!previous.has(key)) return previous; const kept = new Set(previous); kept.delete(key); return kept })
        })
        .catch(() => { if (live) setFailed(previous => new Set(previous).add(key)) })
        .then(() => { if (live) setTick(n => n + 1) })
        .then(next)
    }
    void Promise.all([next(), next(), next()])
    return () => { live = false }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keys, attempt])
  return {
    /** The dive, `null` when the member has none to show, `undefined` while loading or after a failure. */
    dive: (member: Who) => newest.get(keyOf(viewer, member)),
    failed: (member: Who) => failed.has(keyOf(viewer, member)),
    retry: () => { setFailed(new Set()); setAttempt(n => n + 1) },
  }
}

/** This week's new dives, one tile per member: the tile plays the dive, the name opens the profile. */
export default function NewDivesRail({ members, ago, dives }: { members: MemberSummary[]; ago: (iso: string) => string | null; dives: ReturnType<typeof useNewestDives> }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const shown = members.slice(0, RAIL_LIMIT)
  const keys = shown.map(member => member.user_id).join('|')

  const rail = useRef<HTMLUListElement>(null)
  // Arrows exist only on the sides that hide more tiles.
  const [more, setMore] = useState({ start: false, end: false })
  const measure = () => {
    const el = rail.current
    if (!el) return
    const next = { start: el.scrollLeft > 4, end: el.scrollLeft + el.clientWidth < el.scrollWidth - 4 }
    setMore(previous => previous.start === next.start && previous.end === next.end ? previous : next)
  }
  useEffect(() => {
    measure()
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [keys])
  const slide = (direction: 1 | -1) => rail.current?.scrollBy({
    left: direction * rail.current.clientWidth * .8,
    behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
  })

  return <div className="cm-rail">
    {more.start && <button type="button" className="cm-rail-arrow is-start" aria-label={t('community.railPrevious')} onClick={() => slide(-1)}><ChevronLeft size={20} aria-hidden /></button>}
    <ul className="cm-clips" ref={rail} onScroll={measure}>{shown.map(member => {
      const dive = dives.dive(member)
      const first = member.display_name.split(' ')[0]
      return <li key={member.user_id} className="cm-clip">
        {dive
          ? <button type="button" className="cm-clip-tile" onClick={() => navigate(`/dives?clip=${dive.id}&scope=all`)}
              aria-label={t('community.watchDive', { name: member.display_name, code: dive.dive_code })}>
              {/* Under the picture: who and which dive, so a poster that fails to load still says what plays. */}
              <span className="cm-clip-under" aria-hidden="true"><MemberAvatar member={member} size={48} /></span>
              <MediaThumbnail posterUrl={dive.poster_url} playbackUrl={dive.playback_url} />
              <span className="cm-ig-code"><Play size={13} fill="currentColor" aria-hidden />{dive.dive_code}<small>{dive.height}</small></span>
            </button>
          : dives.failed(member)
            // A failed load says so and can be tried again; the name below still opens the profile.
            ? <button type="button" className="cm-clip-tile is-plain" onClick={dives.retry} aria-label={t('community.posterRetryFor', { name: member.display_name })}>
                <RotateCw size={22} aria-hidden />
                <span className="cm-clip-fallback">{t('community.posterRetry')}</span>
              </button>
          : dive === undefined
            // Loading keeps the poster's shape; the tile only becomes something to tap once it knows what it opens.
            ? <span className="cm-clip-tile is-loading" role="status" aria-label={t('common.loading')} />
            : <Link to={`/users/${member.user_id}`} className="cm-clip-tile is-plain" aria-label={t('community.viewProfileOf', { name: member.display_name })}>
                <MemberAvatar member={member} size={56} />
                <span className="cm-clip-fallback">{t('account.viewProfile')}</span>
              </Link>}
        <Link to={`/users/${member.user_id}`} className="cm-clip-who" title={member.display_name}>
          <MemberAvatar member={member} size={22} />
          <b aria-hidden="true">{first}</b>
          <span className="sr-only">{`${member.display_name}, `}</span>
          <small><time dateTime={member.latest_dive_at!}>{ago(member.latest_dive_at!)}</time></small>
        </Link>
      </li>
    })}</ul>
    {more.end && <button type="button" className="cm-rail-arrow is-end" aria-label={t('community.railNext')} onClick={() => slide(1)}><ChevronRight size={20} aria-hidden /></button>}
  </div>
}
