import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { format, parseISO } from 'date-fns'
import { getProfileMoments, type ProfileMoment } from '../services/communityApi'
import { appLocale } from '../utils/dateLocale'

/** "Moments" above the profile grid: the member's latest firsts, each
 * opening its clip. Nothing shows until there is one. */
export default function ProfileMoments({ userId }: { userId: number }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [items, setItems] = useState<ProfileMoment[]>([])
  useEffect(() => {
    let live = true
    setItems([])
    getProfileMoments(userId).then(page => { if (live) setItems(page.items) }).catch(() => {})
    return () => { live = false }
  }, [userId])
  if (!items.length) return null
  return <section className="cm-moments" aria-label={t('profile.moments')}>
    <h2>{t('profile.moments')}</h2>
    <ul>
      {items.map(moment => <li key={moment.dive_id}>
        <button type="button" onClick={() => navigate(`/dives?clip=${moment.dive_id}&scope=all`)}>
          <span>{t(`clipViewer.moment.${moment.kind}`, {
            code: moment.dive_code, height: moment.height.replace(/^(\d+(?:\.\d+)?)m$/i, '$1 m'),
          })}</span>
          <time dateTime={moment.dive_datetime}>{format(parseISO(moment.dive_datetime), 'd MMM', { locale: appLocale() })}</time>
        </button>
      </li>)}
    </ul>
  </section>
}
