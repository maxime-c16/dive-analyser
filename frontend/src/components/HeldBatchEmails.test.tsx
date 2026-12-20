import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import HeldBatchEmails, { nextMorning } from './HeldBatchEmails'

const renderEmails = () => render(<MemoryRouter><HeldBatchEmails /></MemoryRouter>)

const alice = { diver_id: 7, diver_name: 'Alice', user_id: 2, recipient_name: 'Alice', recipient_email: 'alice@example.test', sessions: 1, clips: 3, queued_at: '2026-10-09T10:00:00' }
const diver = { diver_id: 9, diver_name: 'DIVER', user_id: 4, recipient_name: 'Friend', recipient_email: 'friend@example.test', sessions: 4, clips: 51, queued_at: '2026-12-10T10:00:00' }

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn())
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('HeldBatchEmails', () => {
  it('shows one card per diver and recipient and confirms the whole group with one click', async () => {
    let current = [diver, alice]
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/outbox/release')) {
        expect(JSON.parse(init?.body as string)).toEqual({ groups: [{ diver_id: 9, user_id: 4 }] })
        current = [alice]
        return { ok: true, json: async () => ({ released: 4 }) } as Response
      }
      return { ok: true, json: async () => ({ groups: current, total: current.length, next_offset: null }) } as Response
    })
    renderEmails()
    expect(await screen.findByText('DIVER')).toBeTruthy()
    expect(screen.getByText(/51 dives · 4 sessions/)).toBeTruthy()
    // Another recipient than the diver is named; the diver themself is not repeated.
    expect(screen.getByText('Friend · friend@example.test')).toBeTruthy()
    expect(screen.getByText('alice@example.test')).toBeTruthy()
    expect(screen.getByRole('button', { name: /Send all \(2\)/ })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Send DIVER’s email' }))
    // Sending names the recipient before anything leaves.
    const sheet = screen.getByRole('dialog', { name: /Send DIVER’s dives/ })
    expect(sheet).toHaveTextContent('friend@example.test')
    fireEvent.click(within(sheet).getByRole('button', { name: /^Send$/ }))
    await waitFor(() => expect(screen.getByText(/1 email confirmed/)).toBeTruthy())
    expect(screen.queryByText('DIVER')).toBeNull()
    expect(screen.getByText('Alice')).toBeTruthy()
  })

  it('sends every held email with Send all', async () => {
    let current = [diver, alice]
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/outbox/release')) {
        // Exactly the groups that were on screen when Send all was confirmed.
        expect(JSON.parse(init?.body as string)).toEqual({ groups: [{ diver_id: 9, user_id: 4 }, { diver_id: 7, user_id: 2 }] })
        current = []
        return { ok: true, json: async () => ({ released: 5 }) } as Response
      }
      return { ok: true, json: async () => ({ groups: current, total: current.length, next_offset: null }) } as Response
    })
    renderEmails()
    fireEvent.click(await screen.findByRole('button', { name: /Send all \(2\)/ }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^Send$/ }))
    await waitFor(() => expect(screen.getByText(/No email is waiting/)).toBeTruthy())
    expect(screen.getByText(/2 emails confirmed/)).toBeTruthy()
  })

  it('loads more groups when the queue has several pages', async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const more = String(input).endsWith('offset=50')
      return { ok: true, json: async () => (more
        ? { groups: [alice], total: 2, next_offset: null }
        : { groups: [diver], total: 2, next_offset: 50 }) } as Response
    })
    renderEmails()
    expect(await screen.findByText('DIVER')).toBeTruthy()
    // Bulk actions cover what is on screen; the rest is named, and loading it widens them.
    expect(screen.getByRole('button', { name: /Send the 1 shown/ })).toBeTruthy()
    expect(screen.getByText(/1 shown of 2 waiting/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Show 1 more/ }))
    expect(await screen.findByText('Alice')).toBeTruthy()
    expect(screen.getByRole('button', { name: /Send all \(2\)/ })).toBeTruthy()
  })

  it('shows an empty state when nothing is held', async () => {
    vi.mocked(fetch).mockResolvedValue({ ok: true, json: async () => ({ groups: [] }) } as Response)
    renderEmails()
    expect(await screen.findByText(/No email is waiting/)).toBeTruthy()
  })

  it('schedules a send for the next morning and lists it until then', async () => {
    let current = [alice]
    let scheduled: unknown[] = []
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/outbox/release')) {
        const body = JSON.parse(init?.body as string)
        expect(new Date(body.send_at).getTime()).toBe(nextMorning().getTime())
        current = []
        scheduled = [{ ...alice, queued_at: undefined, send_at: body.send_at.replace('Z', '').replace(/\.\d+$/, '') }]
        return { ok: true, json: async () => ({ released: 1 }) } as Response
      }
      if (String(input).endsWith('/outbox/unschedule')) {
        current = [alice]
        scheduled = []
        return { ok: true, json: async () => ({ held: 1 }) } as Response
      }
      return { ok: true, json: async () => ({ groups: current, total: current.length, next_offset: null, scheduled }) } as Response
    })
    renderEmails()
    fireEvent.click(await screen.findByRole('button', { name: 'Send Alice’s email' }))
    const sheet = screen.getByRole('dialog')
    fireEvent.click(within(sheet).getAllByRole('radio')[1])
    fireEvent.click(within(sheet).getByRole('button', { name: 'Schedule' }))
    expect(await screen.findByText(/1 email scheduled for/)).toBeTruthy()
    expect(screen.getByText('Scheduled')).toBeTruthy()
    expect(screen.getByText(/Goes out .* at 08:00/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel the scheduled email for Alice' }))
    expect(await screen.findByRole('button', { name: 'Send Alice’s email' })).toBeTruthy()
    expect(screen.queryByText('Scheduled')).toBeNull()
  })

  it('names the divers of the session who have no account yet', async () => {
    vi.mocked(fetch).mockResolvedValue({ ok: true, json: async () => ({ groups: [], no_account: [{ diver_id: 48, diver_name: 'Caro', clips: 1, invited: true }] }) } as Response)
    renderEmails()
    expect(await screen.findByText('Caro')).toBeTruthy()
    expect(screen.getByText(/1 dive · invitation link active/)).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Invite Caro' }).getAttribute('href')).toBe('/admin?tab=invites')
  })

  it('finds the next 8:00 in local time', () => {
    expect(nextMorning(new Date(2026, 11, 20, 0, 45)).getTime()).toBe(new Date(2026, 11, 20, 8, 0).getTime())
    expect(nextMorning(new Date(2026, 11, 20, 9, 0)).getTime()).toBe(new Date(2026, 11, 21, 8, 0).getTime())
  })

  it('pages the divers without an account past the first page', async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      if (String(input).includes('/outbox/no-account?offset=1')) {
        return { ok: true, json: async () => ({ items: [{ diver_id: 38, diver_name: 'Raph', clips: 2, invited: false }], total: 2, next_offset: null }) } as Response
      }
      return { ok: true, json: async () => ({ groups: [], no_account: [{ diver_id: 48, diver_name: 'Caro', clips: 1, invited: true }], no_account_total: 2 }) } as Response
    })
    renderEmails()
    expect(await screen.findByText('Caro')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show 1 more' }))
    expect(await screen.findByText('Raph')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Show .* more/ })).toBeNull()
  })
})
