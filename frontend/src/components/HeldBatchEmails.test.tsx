import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import HeldBatchEmails from './HeldBatchEmails'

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
    render(<HeldBatchEmails />)
    expect(await screen.findByText(/DIVER · 51 dives/)).toBeTruthy()
    expect(screen.getByText(/4 sessions/)).toBeTruthy()
    expect(screen.getByRole('button', { name: /Send all \(2\)/ })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Send DIVER’s email' }))
    // Sending names the recipient before anything leaves.
    const sheet = screen.getByRole('dialog', { name: /Send DIVER’s dives/ })
    expect(sheet).toHaveTextContent('friend@example.test')
    fireEvent.click(within(sheet).getByRole('button', { name: /^Send$/ }))
    await waitFor(() => expect(screen.getByText(/1 email confirmed/)).toBeTruthy())
    expect(screen.queryByText(/DIVER/)).toBeNull()
    expect(screen.getByText(/Alice · 3 dives/)).toBeTruthy()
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
    render(<HeldBatchEmails />)
    fireEvent.click(await screen.findByRole('button', { name: /Send all \(2\)/ }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /Send all \(2\)/ }))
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
    render(<HeldBatchEmails />)
    expect(await screen.findByText(/DIVER · 51 dives/)).toBeTruthy()
    // Bulk actions cover what is on screen; the rest is named, and loading it widens them.
    expect(screen.getByRole('button', { name: /Send the 1 shown/ })).toBeTruthy()
    expect(screen.getByText(/1 shown of 2 waiting/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Show 1 more/ }))
    expect(await screen.findByText(/Alice · 3 dives/)).toBeTruthy()
    expect(screen.getByRole('button', { name: /Send all \(2\)/ })).toBeTruthy()
  })

  it('shows an empty state when nothing is held', async () => {
    vi.mocked(fetch).mockResolvedValue({ ok: true, json: async () => ({ groups: [] }) } as Response)
    render(<HeldBatchEmails />)
    expect(await screen.findByText(/No email is waiting/)).toBeTruthy()
  })
})
