import { useBlocker } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import ConfirmDialog from './workspace/ConfirmDialog'

/** Data-router blocker covers Back/Forward, Links and imperative navigation.
 * Query-only tab navigation stays available while the identity draft is dirty.
 */
export default function AccountNavigationGuard({ dirty }: { dirty: boolean }) {
  const { t } = useTranslation()
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && currentLocation.pathname !== nextLocation.pathname)
  if (blocker.state !== 'blocked') return null
  return <ConfirmDialog title={t('admin.account.leaveConfirm')} confirmLabel={t('admin.account.leave')} danger
    onCancel={() => blocker.reset()} onConfirm={() => blocker.proceed()}>
    <p>{t('admin.account.leaveBody')}</p>
  </ConfirmDialog>
}
