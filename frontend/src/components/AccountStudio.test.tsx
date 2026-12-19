import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AccountStudio from './AccountStudio'
import type { AdminUser } from '../services/adminUsersApi'
const user: AdminUser = { user_id: 2, display_name: 'Dana', email: 'dana@example.test', is_admin: false, is_active: true, role: 'friend', created_at: null, live_sessions: 2 }
const preview = { user_id: 2, diver_id: 10, display_name: 'Aqua', currently_bound: false, proposed_bound: true, account_active: true, dive_count: 24, public_dives: 4, other_accounts: 1, before: { view: 4, manage: 0 }, after: { view: 24, manage: 24 } }
function mockFetch({ stale = false, fail = false } = {}) {
  let previewCalls = 0
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST') return Response.json(fail ? { detail: 'Ownership could not be updated' } : { ok: true }, { status: fail ? 503 : 200 })
    if (url.includes('binding-preview')) { previewCalls++; return Response.json(stale && previewCalls > 1 ? { ...preview, other_accounts: 2 } : preview) }
    if (url.includes('access-check')) return Response.json({ user_id: 2, dive_id: 700, diver_id: 10, can_view: false, can_manage: false, account_active: true, explanation: 'Private dive requires ownership', visibility: 'private', checked_at: '2026-10-07T12:00:00Z', scope: 'Authorization only', video_authorized: false })
    if (url.includes('/admin/divers')) return Response.json({ divers: [{ diver_id: 10, display_name: 'Aqua', canonical_name: 'aqua', active: true }], total: 1 })
    return Response.json({ bindings: [], total: 0, viewable_dives: 4, manageable_dives: 0 })
  })
}
beforeEach(() => { vi.restoreAllMocks() })
async function pick(name: string) {
  fireEvent.click(await screen.findByRole('button', { name: 'Link a diver' }))
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(name) }))
}
describe('Dive access', () => {
  it('resolves denied access with a counted confirmation and changes nothing before it', async () => {
    const fetch = mockFetch()
    render(<AccountStudio user={user} onRefresh={vi.fn().mockResolvedValue(undefined)}/>)
    fireEvent.change(screen.getByLabelText('Dive ID'), { target: { value: '700' } })
    fireEvent.click(screen.getByRole('button', { name: 'Run access check' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Link this diver' }))
    const sheet = await screen.findByRole('dialog')
    expect(within(sheet).getByLabelText('Change preview')).toHaveTextContent('24')
    expect(fetch.mock.calls.some(([,init]) => init?.method === 'POST')).toBe(false)
    fireEvent.click(within(sheet).getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(fetch.mock.calls.some(([,init]) => init?.method === 'POST')).toBe(true))
    expect(await screen.findByText('Link updated.')).toBeInTheDocument()
    expect(screen.getByLabelText('Dive ID')).toHaveValue(700)
  })
  it('shows figures that changed meanwhile and asks again before applying', async () => {
    const fetch = mockFetch({ stale: true })
    render(<AccountStudio user={user} onRefresh={vi.fn()}/>)
    await pick('Aqua')
    fireEvent.click(within(await screen.findByRole('dialog', { name: /Link Aqua/ })).getByRole('button', { name: 'Link' }))
    expect(await screen.findByText(/Access changed since this preview/)).toBeInTheDocument()
    expect(fetch.mock.calls.some(([,init]) => init?.method === 'POST')).toBe(false)
    expect(screen.getByRole('dialog')).toHaveTextContent('Other linked accounts: 2')
  })
  it('keeps a failed change in front of you for retry', async () => {
    mockFetch({ fail: true })
    render(<AccountStudio user={user} onRefresh={vi.fn()}/>)
    await pick('Aqua')
    fireEvent.click(within(await screen.findByRole('dialog', { name: /Link Aqua/ })).getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent('Ownership could not be updated'))
    expect(screen.getByLabelText('Change preview')).toBeInTheDocument()
  })
})
