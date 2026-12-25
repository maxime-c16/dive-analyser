import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { api } from '../services/api'
import DiveVideoPlayer from '../components/DiveVideoPlayer'
import PageLoading from '../components/PageLoading'
import { performanceLabel } from '../utils/attemptPresentation'
import { diveTime } from '../utils/diveTime'

type Side = { id: number; dive_code: string; height: string; video_uuid: string; dive_datetime: string | null; performance: string | null }

/** Two plongeons side by side (`/compare?a=…&b=…`): the "then and now" email lands here. */
export default function Compare() {
  const { t, i18n } = useTranslation()
  const [params] = useSearchParams()
  const a = params.get('a') || '', b = params.get('b') || ''
  const [sides, setSides] = useState<Side[] | null | undefined>(undefined)
  const players = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let live = true
    setSides(undefined)
    if (!/^[1-9][0-9]*$/.test(a) || !/^[1-9][0-9]*$/.test(b)) { setSides(null); return }
    Promise.all([a, b].map(id => api.get(`/api/v1/dives/${id}`).then(response => response.data as Side)))
      .then(found => { if (live) setSides(found.every(side => side?.video_uuid) ? found : null) })
      .catch(() => { if (live) setSides(null) })
    return () => { live = false }
  }, [a, b])

  // Muted: an iPhone pauses one video as soon as another plays with sound.
  const playBoth = () => players.current?.querySelectorAll('video').forEach(video => {
    video.muted = true
    void video.play().catch(() => {})
  })

  if (sides === undefined) return <PageLoading />
  if (sides === null) return <p className="p-6 text-sm text-app-muted">{t('compare.missing')}</p>
  const when = (side: Side) => side.dive_datetime
    ? diveTime(side.dive_datetime).toLocaleDateString(i18n.language, { day: 'numeric', month: 'long', year: 'numeric' }) : ''
  return (
    <div className="mx-auto max-w-5xl px-3 py-5 sm:px-6">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold tracking-tight text-app-text">
          {t('compare.title')} · {sides[1].dive_code} {sides[1].height}
        </h1>
        <button type="button" className="app-btn-primary touch-target px-4 py-2 text-sm" onClick={playBoth}>
          {t('compare.playBoth')}
        </button>
      </div>
      <div ref={players} className="grid grid-cols-2 gap-2 sm:gap-4">
        {sides.map(side => (
          <section key={side.id} className="min-w-0">
            <div className="overflow-hidden rounded-xl border border-app bg-black">
              <DiveVideoPlayer diveCode={side.dive_code} height={side.height} videoUuid={side.video_uuid} />
            </div>
            <p className="mt-2 text-sm font-semibold text-app-text">{side.performance ? performanceLabel(side.performance) : ''}</p>
            <Link to={`/dives?clip=${side.id}&scope=all`} className="text-sm text-app-muted underline">{when(side)}</Link>
          </section>
        ))}
      </div>
    </div>
  )
}
