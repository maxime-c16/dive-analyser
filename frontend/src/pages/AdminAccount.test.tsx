import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AccountWorkspace } from './AdminAccount'
const account = { user_id: 2, display_name: 'Dana', email: 'dana@example.test', is_admin: false, is_active: true, role: 'friend', created_at: '2026-01-01T00:00:00', live_sessions: 2, diver_ids: [10], diver_binding_total: 1 }
function mockFetch(fail = false) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'PATCH') return Response.json(fail ? { detail: 'Email already in use' } : { ...account, ...JSON.parse(String(init.body)) }, { status: fail ? 409 : 200 })
    if (init?.method === 'DELETE') return Response.json({ ok: true })
    if (url.includes('/access-studio')) return Response.json({ bindings: [{ diver_id: 10, display_name: 'Aqua', dive_count: 5 }], total: 1, viewable_dives: 5, manageable_dives: 5 })
    if (url.includes('/admin/divers')) return Response.json({ divers: [{ diver_id: 10, display_name: 'Aqua', canonical_name: 'aqua', active: true, bound_to_user: true }, { diver_id: 11, display_name: 'Beth', canonical_name: 'beth', active: true, bound_to_user: false }], total: 2 })
    return Response.json(account)
  })
}
beforeEach(() => { vi.restoreAllMocks() })
describe('AccountWorkspace', () => {
  it('keeps typed identity edits in the sheet after an API error', async () => {
    mockFetch(true)
    render(<AccountWorkspace accountId={2} currentUserId={1} section="profile" onSection={vi.fn()} onBack={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }))
    const sheet = screen.getByRole('dialog', { name: 'Name and email' })
    const name = within(sheet).getByLabelText('Display name')
    fireEvent.change(name, { target: { value: 'Changed' } })
    fireEvent.click(within(sheet).getByRole('button', { name: 'Save changes' }))
    expect(await within(sheet).findByRole('alert')).toHaveTextContent('Email already in use')
    expect(name).toHaveValue('Changed')
    // The account on screen is still the saved one.
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Dana')
  })
  it('asks before a tap outside throws away typed identity edits', async () => {
    mockFetch()
    render(<AccountWorkspace accountId={2} currentUserId={1} section="profile" onSection={vi.fn()} onBack={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }))
    const sheet = screen.getByRole('dialog', { name: 'Name and email' })
    fireEvent.change(within(sheet).getByLabelText('Display name'), { target: { value: 'Half typed' } })
    fireEvent.mouseDown(sheet.parentElement!)
    expect(within(sheet).getByText('Discard what you typed?')).toBeInTheDocument()
    fireEvent.click(within(sheet).getByRole('button', { name: 'Keep editing' }))
    expect(within(sheet).getByLabelText('Display name')).toHaveValue('Half typed')
    fireEvent.mouseDown(sheet.parentElement!)
    fireEvent.click(within(sheet).getByRole('button', { name: 'Discard' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
  it('suspends an account only after confirmation', async () => {
    const fetch = mockFetch()
    render(<AccountWorkspace accountId={2} currentUserId={1} section="profile" onSection={vi.fn()} onBack={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Suspend account' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('2 open sessions are signed out')
    expect(fetch.mock.calls.some(([, init]) => init?.method === 'PATCH')).toBe(false)
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Suspend account' }))
    await waitFor(() => expect(fetch.mock.calls.some(([, init]) => init?.method === 'PATCH')).toBe(true))
    expect(await screen.findByRole('button', { name: 'Restore account' })).toBeInTheDocument()
  })
})

it('confirms a role change before saving', async () => {
  const fetch = mockFetch()
  render(<AccountWorkspace accountId={2} currentUserId={1} section="profile" onSection={vi.fn()} onBack={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Make administrator' }))
  const sheet = await screen.findByRole('dialog')
  expect(sheet).toHaveTextContent('signs out its sessions')
  // Nothing is saved until the sheet is confirmed, and then only the role is sent.
  expect(fetch.mock.calls.some(([, init]) => init?.method === 'PATCH')).toBe(false)
  fireEvent.click(within(sheet).getByRole('button', { name: 'Make administrator' }))
  await waitFor(() => expect(fetch.mock.calls.find(([, init]) => init?.method === 'PATCH')?.[1]?.body).toBe(JSON.stringify({ role: 'administrator' })))
})
