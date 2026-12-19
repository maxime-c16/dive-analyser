import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useModalOverlay } from '../../utils/overlays'

/** One confirmation for every consequential action: the title asks, the
 * button repeats the verb, and destructive actions are red. */
export default function ConfirmDialog({ title, children, confirmLabel, danger = false, busy = false, form = false, onCancel, onConfirm }: {
  title: string
  children?: ReactNode
  confirmLabel?: string
  danger?: boolean
  busy?: boolean
  /** A wider sheet whose children hold their own actions. */
  form?: boolean
  onCancel: () => void
  onConfirm?: () => void
}) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDivElement>(null)
  const overlayRef = useRef<HTMLDivElement>(null)
  const bodyId = useId()
  // A form sheet remembers its fields as they opened: closing by accident
  // (Escape, a tap outside) asks before throwing away what was typed.
  const fields = () => Array.from(ref.current?.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>('input, select, textarea') ?? [])
    .map(field => field instanceof HTMLInputElement && (field.type === 'checkbox' || field.type === 'radio') ? String(field.checked) : field.value).join('\u0001')
  const opened = useRef<string | null>(null)
  useEffect(() => { opened.current = fields() }, [])
  const [leaving, setLeaving] = useState(false)
  const keep = useRef<HTMLButtonElement>(null)
  useEffect(() => { if (leaving) keep.current?.focus() }, [leaving])
  const dismiss = () => {
    if (busy) return
    if (form && !leaving && opened.current !== null && fields() !== opened.current) { setLeaving(true); return }
    onCancel()
  }
  useModalOverlay(ref, {
    layer: 100,
    isolationRef: overlayRef,
    initialFocus: () => ref.current?.querySelector<HTMLElement>(form ? 'input, select, button' : 'button') ?? null,
    onClose: dismiss,
  })
  return <div ref={overlayRef} className="ws-dialog-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) dismiss() }}>
    <div ref={ref} tabIndex={-1} className={`ws-dialog${form ? ' is-form' : ''}`} role="dialog" aria-modal="true" aria-label={title} aria-describedby={!form && children ? bodyId : undefined}>
      <h2>{title}</h2>
      {form && leaving && <div className="ws-dialog-leave" role="alert">
        <p>{t('common.discardTyped')}</p>
        <button type="button" ref={keep} className="ws-btn" onClick={() => setLeaving(false)}>{t('common.keepEditing')}</button>
        <button type="button" className="ws-btn is-danger" onClick={onCancel}>{t('common.discard')}</button>
      </div>}
      {form ? children : <>
        <div className="ws-dialog-body" id={bodyId}>{children}</div>
        <div className="ws-dialog-actions">
          <button type="button" className="ws-btn" disabled={busy} onClick={onCancel}>{t('common.cancel')}</button>
          <button type="button" className={`ws-btn ${danger ? 'is-danger is-solid' : 'is-primary'}`} disabled={busy} onClick={onConfirm}>
            {busy ? t('common.working') : confirmLabel ?? t('common.confirm')}
          </button>
        </div>
      </>}
    </div>
  </div>
}
