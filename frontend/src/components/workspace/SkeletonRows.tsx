import { useTranslation } from 'react-i18next'

/** Placeholder rows at the height of the rows they stand in for. */
export default function SkeletonRows({ count = 6, height = 76, avatar = 52 }: { count?: number; height?: number; avatar?: number }) {
  const { t } = useTranslation()
  return <div className="ws-skel" role="status">
    <span className="sr-only">{t('common.loading')}</span>
    {Array.from({ length: count }, (_, index) => (
      <div key={index} style={{ height }} aria-hidden="true">
        <i style={{ width: avatar, height: avatar }} />
        <span><i /><i /></span>
      </div>
    ))}
  </div>
}
