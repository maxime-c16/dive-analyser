import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Copy, Search } from 'lucide-react'
import { checkAccountAccess, type AccountAccessCheck, adminError } from '../services/adminUsersApi'
export default function AccountInvestigation({ accountId, onResolve, refreshToken = 0 }: { accountId: number; onResolve?: (diverId: number) => void; refreshToken?: number }) {
  const { t, i18n } = useTranslation()
  const [dive, setDive] = useState('')
  const [result, setResult] = useState<AccountAccessCheck | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [summary, setSummary] = useState('')
  const requestVersion = useRef(0)
  useEffect(() => { requestVersion.current++; setResult(null); setSummary(''); setError(''); setLoading(false) }, [accountId, refreshToken])
  async function investigate() {
    const version = ++requestVersion.current
    setLoading(true); setError(''); setResult(null); setSummary('')
    try { const checked = await checkAccountAccess(accountId, Number(dive)); if (version === requestVersion.current) setResult(checked) } catch (reason) { if (version === requestVersion.current) setError(adminError(reason, t)) } finally { if (version === requestVersion.current) setLoading(false) }
  }
  const verdict = (allowed: boolean) => t(allowed ? 'admin.check.allowed' : 'admin.check.denied')
  async function copySummary() {
    if (!result) return
    const text = `${t('admin.check.summary', { account: result.user_id, dive: result.dive_id, view: verdict(result.can_view), manage: verdict(result.can_manage), explanation: result.explanation, date: new Date(result.checked_at).toLocaleString(i18n.language), interpolation: { escapeValue: false } })}\n${result.scope}`
    try { await navigator.clipboard.writeText(text); setSummary(t('admin.check.copied')) } catch { setSummary(text) }
  }
  return <section className="account-panel">
    <h2>{t('admin.check.title')}</h2>
    <p className="ws-lede">{t('admin.check.hint')}</p>
    <form className="account-inline" onSubmit={event => { event.preventDefault(); void investigate() }}>
      <label className="account-search">{t('admin.check.diveId')}
        <input type="number" min={1} step={1} required disabled={loading} value={dive} onChange={event => { setDive(event.target.value); setResult(null); setSummary('') }} placeholder="1234" />
      </label>
      <button className="ws-btn" disabled={loading}><Search size={16} aria-hidden />{loading ? t('admin.check.running') : t('admin.check.run')}</button>
    </form>
    {error && <p role="alert" className="ws-notice is-error">{error}</p>}
    {result && <div className="account-investigation-result">
      <div className="account-metrics">
        <div><span>{t('admin.check.viewing')}</span><strong>{verdict(result.can_view)}</strong></div>
        <div><span>{t('admin.check.management')}</span><strong>{verdict(result.can_manage)}</strong></div>
      </div>
      <p>{result.explanation}</p>
      <dl className="account-facts">
        <div><dt>{t('admin.check.diver')}</dt><dd>{result.diver_id === null ? t('admin.check.unassigned') : `#${result.diver_id}`}</dd></div>
        <div><dt>{t('admin.check.visibility')}</dt><dd>{result.visibility}</dd></div>
        <div><dt>{t('admin.check.video')}</dt><dd>{result.video_authorized === null ? t('admin.check.noVideo') : verdict(result.video_authorized)}</dd></div>
        <div><dt>{t('admin.check.checkedAt')}</dt><dd>{new Date(result.checked_at).toLocaleString(i18n.language)}</dd></div>
      </dl>
      <p className="ws-lede">{result.scope}</p>
      <div className="account-inline">
        {onResolve && result.account_active && !result.can_manage && result.diver_id !== null && <button type="button" className="ws-btn is-primary" onClick={() => onResolve(result.diver_id!)}>{t('admin.check.resolve')}</button>}
        <button type="button" className="ws-btn" onClick={() => void copySummary()}><Copy size={16} aria-hidden />{t('admin.check.copy')}</button>
      </div>
    </div>}
    {summary && <p role="status" className="ws-lede" style={{ whiteSpace: 'pre-wrap' }}>{summary}</p>}
  </section>
}
