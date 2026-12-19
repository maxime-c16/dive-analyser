import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AdminDiverInvites from './AdminDiverInvites'

const directory = [
  { diver_id: 10, display_name: 'Aqua', canonical_name: 'aqua', active: true, bound_to_user: true, has_live_invite: false },
  { diver_id: 11, display_name: 'Beth', canonical_name: 'beth', active: true, bound_to_user: false, has_live_invite: false },
  { diver_id: 12, display_name: 'Cleo', canonical_name: 'cleo', active: true, bound_to_user: false, has_live_invite: true },
]

const liveInvites = [
  {
    invite_id: 44,
    diver_id: 12,
    diver_name: 'Cleo',
    status: 'live',
    created_at: '2026-10-01T10:00:00',
    expires_at: '2026-10-08T10:00:00',
    used_at: null,
    revoked_at: null,
    created_by_user_id: 1,
    user_id: null,
  },
]

function mockFetch(options: { created?: Record<string, unknown>; fail?: boolean } = {}) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    const method = init?.method ?? 'GET'
    if (options.fail) return Response.json({ detail: 'boom' }, { status: 500 })
    if (method === 'POST' && url.includes('/invites')) {
      return Response.json(
        {
          invite_id: 99,
          diver_id: 11,
          diver_name: 'Beth',
          status: 'live',
          invite_url: 'https://dive.test/invite#t=secret-token',
          email_sent: null,
          email_error: null,
          created_at: '2026-10-02T09:00:00',
          expires_at: '2026-10-09T09:00:00',
          used_at: null,
          revoked_at: null,
          created_by_user_id: 1,
          user_id: null,
          ...options.created,
        },
        { status: 201 },
      )
    }
    if (method === 'DELETE' && url.includes('/api/v1/admin/invites/')) {
      return Response.json({ invite_id: 44, diver_id: 12, diver_name: 'Cleo', status: 'revoked' })
    }
    if (url.includes('/api/v1/admin/invites')) {
      const params = new URL(url, 'http://x').searchParams
      const limit = Number(params.get('limit') ?? 50)
      const offset = Number(params.get('offset') ?? 0)
      // The fixture row first, then enough extras that more than one page
      // exists, so pagination is observable rather than theoretical.
      const all = [
        ...liveInvites,
        ...Array.from({ length: 59 }, (_, i) => ({
          ...liveInvites[0],
          invite_id: 1000 + i,
          diver_id: 12,
          diver_name: `Extra ${i}`,
        })),
      ]
      return Response.json({ invites: all.slice(offset, offset + limit), total: all.length, limit, offset })
    }
    if (url.includes('/api/v1/admin/divers')) {
      return Response.json({ divers: directory, total: directory.length, limit: 200, offset: 0 })
    }
    return Response.json({ detail: 'unexpected' }, { status: 500 })
  })
}

beforeEach(() => {
  vi.restoreAllMocks()
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function rowOf(name: string) {
  // The first list holds divers with no account; the second, links not used yet.
  return within(screen.getAllByRole('list')[0]).getByText(name).closest('li') as HTMLElement
}

async function createLinkFor(name: string, email?: string) {
  await screen.findByText(name)
  fireEvent.click(within(rowOf(name)).getByRole('button'))
  const sheet = screen.getByRole('dialog')
  if (email) fireEvent.change(within(sheet).getByLabelText(/email/i), { target: { value: email } })
  fireEvent.click(within(sheet).getByRole('button', { name: email ? 'Send invite' : 'Create link' }))
}

describe('AdminDiverInvites', () => {
  it('offers a link only for diver names no account owns yet', async () => {
    mockFetch()
    render(<AdminDiverInvites />)
    await screen.findByText('Beth')
    // Aqua already has an account: no invite action, and it is not listed.
    expect(screen.queryByText('Aqua')).not.toBeInTheDocument()
    expect(within(rowOf('Beth')).getByRole('button', { name: 'Invite' })).toBeInTheDocument()
    // Cleo already has a link: the action says a new one replaces it.
    expect(within(rowOf('Cleo')).getByRole('button', { name: 'New link' })).toBeInTheDocument()
  })

  it('shows the minted link once, with a copy action', async () => {
    const fetch = mockFetch()
    render(<AdminDiverInvites />)
    await screen.findByText('Beth')
    fireEvent.click(within(rowOf('Beth')).getByRole('button', { name: 'Invite' }))
    // Opening the sheet creates nothing yet.
    expect(fetch.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Create link' }))
    expect(await screen.findByText(/link ready for beth/i)).toBeInTheDocument()
    expect(screen.getByText(/https:\/\/dive\.test\/invite#t=secret-token/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /copy link/i }))
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith('https://dive.test/invite#t=secret-token'))
  })

  it('warns that the link is shown once and keeps the mailer error visible', async () => {
    mockFetch({ created: { email_sent: false, email_error: 'email not configured' } })
    render(<AdminDiverInvites />)
    await createLinkFor('Beth', 'lea@example.test')
    expect(await screen.findByText(/shown only once/i)).toBeInTheDocument()
    expect(screen.getByText(/email not configured/i)).toBeInTheDocument()
  })

  it('lists outstanding invitations and revokes them after confirmation', async () => {
    const fetch = mockFetch()
    render(<AdminDiverInvites />)
    await screen.findByText('Extra 0')
    const cleoRow = within(screen.getAllByRole('list')[1]).getByText('Cleo').closest('li') as HTMLElement
    expect(within(cleoRow).getByText('Valid')).toBeInTheDocument()
    fireEvent.click(within(cleoRow).getByRole('button', { name: 'Revoke' }))
    expect(fetch.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Revoke' }))
    await waitFor(() =>
      expect(fetch.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(true),
    )
  })

  it('surfaces a failed request instead of showing an empty list', async () => {
    mockFetch({ fail: true })
    render(<AdminDiverInvites />)
    expect(await screen.findByRole('alert')).toHaveTextContent('boom')
  })

  it('pages through outstanding invitations instead of truncating at one page', async () => {
    const fetch = mockFetch()
    render(<AdminDiverInvites />)
    expect(await screen.findByText('1–50 of 60')).toBeInTheDocument()
    expect(screen.queryByText('Extra 58')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /next/i }))
    // The request is driven by offset, so later rows are reachable at all.
    const requested = () =>
      fetch.mock.calls.map(([input]) => String(input)).filter((u) => u.includes('/api/v1/admin/invites'))
    await waitFor(() => expect(requested().some((u) => u.includes('offset=50'))).toBe(true))
    // Second page renders the rows the first page could not reach.
    expect(await screen.findByText('Extra 58')).toBeInTheDocument()
  })
})
