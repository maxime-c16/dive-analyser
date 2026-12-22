import type { AppNotification } from '../services/notificationsApi'
import { formatRemaining } from '../services/transfers'

const detectionTitles = {
  started: 'detectionStarted',
  ready: 'detectionReady',
  empty: 'detectionDone',
  failed: 'detectionFailedTitle',
}

/** Translate only exact templates emitted by our producers; preserve custom text. */
export function notificationText(
  item: Pick<AppNotification, 'type' | 'title' | 'body' | 'detection'>,
  t: (key:string, values?:Record<string, unknown>) => string,
  language = 'fr',
) {
  let { title, body } = item
  if (item.type === 'new_video' && ['New video synced', 'New videos synced'].includes(title)) {
    title = t(title === 'New videos synced' ? 'notifications.generated.videosSynced' : 'notifications.generated.videoSynced')
    const batch = body?.match(/^(\d+) new clips synced$/)
    if (batch) body = t('notifications.generated.clipsSynced', { count:Number(batch[1]) })
    else if (body?.endsWith(' synced')) body = t('notifications.generated.clipSynced', { label:body.slice(0, -7) })
  }
  const uploader = item.type === 'new_video' && title.match(/^New video from (.+)$/)
  if (uploader) title = t('notifications.generated.videoFrom', { name:uploader[1] })
  if (item.type === 'milestone' && title === 'New milestone') {
    title = t('notifications.generated.milestone')
    const found = body?.match(/^(?:A new milestone was|(\d+) new milestones) detected$/)
    if (found) body = t('notifications.generated.milestonesDetected', { count:Number(found[1] ?? 1) })
  }
  // The server stores these titles in English; show them in the app's language.
  if (item.type === 'new_comment' && title === 'New comment') title = t('notifications.generated.comment')
  if (item.type === 'comment_reply' && title === 'New reply') title = t('notifications.generated.reply')
  if (item.type === 'direct_message' && title === 'New message') {
    title = t('notifications.generated.message')
    const sender = body?.match(/^(.+) sent you a message\.$/)
    if (sender) body = t('notifications.generated.messageFrom', { name:sender[1] })
  }
  if (item.type === 'session_detection' && item.detection) {
    const { outcome, count, date, eta_minutes, sorted } = item.detection
    title = t(`notifications.generated.${detectionTitles[outcome]}`)
    const time = eta_minutes ? formatRemaining(eta_minutes * 60, language) : null
    const detail = {
      started: time ? t('notifications.generated.detectionStartedEstimate', { time }) : t('notifications.generated.detectionStartedBody'),
      ready: [
        ...(count || !sorted ? [t('notifications.generated.detectionToTriage', { count })] : []),
        ...(sorted ? [t('notifications.generated.detectionSorted', { count: sorted })] : []),
      ].join(' · '),
      failed: t('notifications.generated.detectionFailedBody'),
      empty: t('notifications.generated.detectionNone'),
    }[outcome]
    const day = date ? new Intl.DateTimeFormat(language, { day: 'numeric', month: 'short' }).format(new Date(`${date}T12:00:00`)) : null
    body = day ? `${day} · ${detail}` : detail
  }
  return { title, body }
}
