import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Megaphone, MessageSquare } from 'lucide-react'
import { startConversation, startOfficialConversation } from '../../services/messagesApi'
export default function ProfileMessageButton({ userId, className, official = false, iconOnly = false, recipient }: { recipient?: string; userId: number; className?: string; official?: boolean; /** A square icon button; the label is its accessible name. */ iconOnly?: boolean }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  return <div><button className={className ?? "touch-target inline-flex items-center justify-center gap-2 whitespace-nowrap border border-app-accent bg-app-accent px-4 text-sm font-semibold text-black hover:bg-app-accent/90 disabled:opacity-60"} disabled={busy} onClick={async () => {
    setBusy(true); setError(false)
    try {
      const start = official ? startOfficialConversation : startConversation
      const c = await start(userId)
      navigate(`/messages/${c.id}${official ? '?mailbox=team' : ''}`)
    }
    catch { setError(true) } finally { setBusy(false) }
  }} aria-label={recipient ? t('community.writeTo', { name: recipient }) : iconOnly ? t(official ? 'messages.writeAsTeam' : 'messages.message') : undefined} title={iconOnly ? t(official ? 'messages.writeAsTeam' : 'messages.message') : undefined}>
    {iconOnly && official ? <Megaphone className="h-[18px] w-[18px]" aria-hidden /> : <MessageSquare className="h-4 w-4" aria-hidden />}
    {!iconOnly && t(official ? 'messages.writeAsTeam' : 'messages.message')}</button>{error && <p role="alert" className="text-sm text-red-400">{t('messages.error')}</p>}</div>
}
