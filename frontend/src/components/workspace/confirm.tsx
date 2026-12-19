import { useEffect, useState } from 'react'
import ConfirmDialog from './ConfirmDialog'

type Request = { title: string; body?: string; confirmLabel?: string; danger?: boolean }
let host: ((request: Request, settle: (ok: boolean) => void) => void) | null = null

/** Ask through the page's shared confirmation sheet. Without a mounted host
 * (a component rendered on its own) the browser prompt stands in. */
export function askConfirm(request: Request): Promise<boolean> {
  if (!host) return Promise.resolve(window.confirm([request.title, request.body].filter(Boolean).join('\n')))
  return new Promise(resolve => host!(request, resolve))
}

/** Mount once per page that calls `askConfirm`. */
export function ConfirmHost() {
  const [pending, setPending] = useState<{ request: Request; settle: (ok: boolean) => void } | null>(null)
  useEffect(() => {
    host = (request, settle) => setPending(previous => { previous?.settle(false); return { request, settle } })
    return () => { host = null }
  }, [])
  if (!pending) return null
  const answer = (ok: boolean) => { pending.settle(ok); setPending(null) }
  return <ConfirmDialog title={pending.request.title} confirmLabel={pending.request.confirmLabel} danger={pending.request.danger}
    onCancel={() => answer(false)} onConfirm={() => answer(true)}>
    {pending.request.body && <p>{pending.request.body}</p>}
  </ConfirmDialog>
}
