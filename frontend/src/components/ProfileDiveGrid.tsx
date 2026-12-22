import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { format } from 'date-fns'
import { diveTime } from '../utils/diveTime'
import { Lock, Play } from 'lucide-react'
import { getProfileDives, type ProfileDive } from '../services/communityApi'
import { DateGroupActions, RATING_BADGE, groupByDay } from './LibraryCards'
import PageLoading from './PageLoading'
import MediaThumbnail from './MediaThumbnail'
import { appLocale } from '../utils/dateLocale'
import { ratingShort, ratingText, type Attempt } from '../utils/attemptPresentation'

/** Profile rows as Library attempts, for the shared day grouping and actions. */
function asAttempt(dive: ProfileDive): Attempt {
  return {
    id: dive.id, dive_code: dive.dive_code, height: dive.height, dive_datetime: dive.dive_datetime,
    performance: dive.performance ?? '', phase1_performance: dive.phase1_performance ?? null, phase2_performance: dive.phase2_performance ?? null,
    thumb_url: dive.poster_url,
    // The day's download only needs to know a clip exists (it fetches by id).
    // Older servers say nothing: a preview means a video.
    video_uuid: (dive.has_video ?? !!(dive.poster_url || dive.playback_url)) ? `dive-${dive.id}` : null,
  } as unknown as Attempt
}

/**
 * The profile grid, laid out like an Instagram profile: three columns edge
 * to edge, tall tiles, the dive code where Instagram puts the view count and
 * the rating where it puts the reel glyph. Days stay as slim separators with
 * their download (our own feature).
 */
export default function ProfileDiveGrid({ userId }: { userId: number }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [dives, setDives] = useState<ProfileDive[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(false)
  const generation = useRef(0)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const current = ++generation.current
    setDives([]); setCursor(null); setLoading(true); setError(false)
    getProfileDives(userId).then(page => {
      if (current !== generation.current) return
      setDives(page.items); setCursor(page.next_before)
    }).catch(() => { if (current === generation.current) setError(true) })
      .finally(() => { if (current === generation.current) setLoading(false) })
    return () => { generation.current++ }
  }, [userId, retry])
  async function more() {
    if (!cursor || loading) return
    const current = generation.current
    setLoading(true); setError(false)
    try {
      const page = await getProfileDives(userId, cursor)
      if (current !== generation.current) return
      setDives(previous => [...previous, ...page.items]); setCursor(page.next_before)
    } catch { if (current === generation.current) setError(true) }
    finally { if (current === generation.current) setLoading(false) }
  }
  const groups = useMemo(() => groupByDay(dives.map(asAttempt)), [dives])
  const byId = useMemo(() => new Map(dives.map(dive => [dive.id, dive])), [dives])
  return <section className="cm-ig-grid-wrap" aria-label={t('community.dives')}>
    {groups.map((group, index) => {
      // The last day may continue on the next page: its count and download
      // wait until it is complete, so neither silently misses clips.
      const partial = !!cursor && index === groups.length - 1
      return <section key={group.key} className="cm-ig-day" aria-label={group.label}>
      <div className="cm-ig-day-head">
        <h2>{group.label}</h2>
        <span>{partial ? null : group.items.length}</span>
        {!partial && <DateGroupActions sessions={[]} dives={group.items} />}
      </div>
      <div className="cm-ig-grid">
        {group.items.map(attempt => {
          const dive = byId.get(attempt.id)
          return <button key={attempt.id} type="button" className="cm-ig-tile" data-attempt-id={attempt.id}
            onClick={() => navigate(`/dives?clip=${attempt.id}&scope=all`)}
            // Distinct per dive (time of day) and saying what the tile shows.
            aria-label={[
              t('dives.openAttemptAria', { code: attempt.dive_code, date: format(diveTime(attempt.dive_datetime), 'd MMM yyyy · HH:mm', { locale: appLocale() }) }),
              attempt.height,
              attempt.performance ? ratingText(attempt) : null,
              dive?.visibility === 'private' ? t('community.privateDive') : null,
            ].filter(Boolean).join(' · ')}>
            {/* Poster, else a ready local web preview: never a B2 original from a tile. */}
            <MediaThumbnail posterUrl={dive?.poster_url} playbackUrl={dive?.playback_url} />
            {attempt.performance && <span className={`cm-ig-rating ${RATING_BADGE[attempt.performance] ?? 'bg-app-muted'}`} title={ratingText(attempt)}>{ratingShort(attempt.performance)}</span>}
            {dive?.visibility === 'private' && <span className="cm-ig-private" title={t('community.privateDive')}><Lock size={12} aria-hidden="true" /></span>}
            <span className="cm-ig-code"><Play size={13} fill="currentColor" aria-hidden="true" />{attempt.dive_code}<small>{attempt.height}</small></span>
          </button>
        })}
      </div>
    </section>
    })}
    {loading && dives.length === 0 && <PageLoading />}
    {loading && dives.length > 0 && <p role="status" className="ws-empty">{t('common.loading')}</p>}
    {error && <p role="alert" className="ws-notice is-error">{t('community.divesError')} <button type="button" onClick={() => { if (cursor) void more(); else setRetry(previous => previous + 1) }}>{t('common.retry')}</button></p>}
    {!loading && !error && dives.length === 0 && <p className="ws-empty">{t('community.noDives')}</p>}
    {cursor && <div style={{ display: 'grid', marginTop: 16 }}><button type="button" onClick={() => void more()} disabled={loading} className="ca-pill cm-more">{t('community.moreDives')}</button></div>}
  </section>
}
