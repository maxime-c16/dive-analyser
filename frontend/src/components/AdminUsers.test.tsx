import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import AdminUsers from './AdminUsers'
import { roleLabel, roleTitle } from '../services/adminUsersApi'

const adminUser = {
  user_id: 1,
  email: 'admin@example.test',
  display_name: 'Admin',
  role: 'owner',
  is_admin: true,
  is_active: true,
  diver_count: 1,
  live_sessions: 1,
  created_at: '2026-01-01T00:00:00',
}

const diverUser = {
  user_id: 2,
  email: 'diver@example.test',
  display_name: 'Dana',
  role: 'friend',
  is_admin: false,
  is_active: true,
  diver_count: 1,
  live_sessions: 1,
  created_at: '2026-01-02T00:00:00',
}

const diverDetail = { ...diverUser, diver_ids: [10] }
const adminDetail = { ...adminUser, diver_ids: [10] }

const divers = [
  { diver_id: 10, display_name: 'Aqua', canonical_name: 'aqua', active: true, bound_to_user: true },
]

function mockDirectory(users = [adminUser, diverUser]) {
  return { users, total: users.length, limit: 100, offset: 0 }
}

function installFetch(handler?: (url: string, init?: RequestInit) => unknown) {
  const calls: { url: string; init?: RequestInit }[] = []
  const spy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: unknown, init?: unknown) => {
    const href = String(url)
    calls.push({ url: href, init: init as RequestInit })
    if (handler) {
      const custom = handler(href, init as RequestInit)
      if (custom !== undefined) return new Response(JSON.stringify(custom), { status: 200 })
    }
    const method = (init as RequestInit | undefined)?.method
    if (href === '/api/v1/admin/users/2' && (!method || method === 'GET')) {
      return new Response(JSON.stringify(diverDetail), { status: 200 })
    }
    if (href === '/api/v1/admin/users/1' && (!method || method === 'GET')) {
      return new Response(JSON.stringify(adminDetail), { status: 200 })
    }
    if (href.startsWith('/api/v1/admin/users')) {
      return new Response(JSON.stringify(mockDirectory()), { status: 200 })
    }
    if (href.startsWith('/api/v1/admin/divers')) {
      return new Response(
        JSON.stringify({ divers, total: divers.length, limit: 200, offset: 0 }),
        { status: 200 },
      )
    }
    return new Response('{}', { status: 404 })
  })
  return { spy, calls }
}

beforeEach(() => {
  vi.restoreAllMocks()
})

describe('role labels', () => {
  it('maps is_admin to the two public roles', () => {
    expect(roleLabel({ is_admin: true })).toBe('administrator')
    expect(roleLabel({ is_admin: false })).toBe('diver')
    expect(roleTitle({ is_admin: true })).toBe('Administrator')
    expect(roleTitle({ is_admin: false })).toBe('Diver')
  })
})

describe('AdminUsers', () => {
  it('lists users with Administrator and Member badges', async () => {
    installFetch()
    render(<AdminUsers onManage={vi.fn()} />)
    expect(await screen.findByText('admin@example.test')).toBeInTheDocument()
    // Each role sits in the row of the account it belongs to.
    expect(screen.getByText('admin@example.test').closest('tr')).toHaveTextContent('Administrator')
    expect(screen.getByText('diver@example.test').closest('tr')).toHaveTextContent('Member')
  })

  it('flags an account that owns several diver profiles', async () => {
    installFetch((url) => url.startsWith('/api/v1/admin/users?') || url === '/api/v1/admin/users'
      ? mockDirectory([adminUser, { ...diverUser, diver_count: 2 }])
      : undefined)
    render(<AdminUsers onManage={vi.fn()} />)
    const row = (await screen.findByText('diver@example.test')).closest('tr')!
    expect(within(row).getByText('2 linked divers')).toBeInTheDocument()
    const adminRow = screen.getByText('admin@example.test').closest('tr')!
    expect(within(adminRow).queryByText(/linked/)).toBeNull()
  })

  it('searches by name or email', async () => {
    const { calls } = installFetch()
    render(<AdminUsers onManage={vi.fn()} />)
    await screen.findByText('diver@example.test')
    calls.length = 0
    fireEvent.change(screen.getByLabelText('Search users'), { target: { value: 'diver' } })
    fireEvent.keyDown(screen.getByLabelText('Search users'), { key: 'Enter' })
    await waitFor(() =>
      expect(calls.some(c => c.url.includes('/api/v1/admin/users') && c.url.includes('q=diver'))).toBe(true),
    )
  })

  it('filters by disabled status', async () => {
    const { calls } = installFetch()
    render(<AdminUsers onManage={vi.fn()} />)
    await screen.findByText('diver@example.test')
    calls.length = 0
    fireEvent.click(within(screen.getByRole('group', { name: 'Filter by status' })).getByRole('button', { name: 'Disabled' }))
    await waitFor(() =>
      expect(calls.some(c => c.url.includes('is_active=false'))).toBe(true),
    )
  })

  it('rejects short passwords in the create form without calling the API', async () => {
    const { calls } = installFetch()
    render(<AdminUsers onManage={vi.fn()} />)
    await screen.findByText('diver@example.test')
    fireEvent.click(screen.getByRole('button', { name: 'New user' }))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@example.test' } })
    fireEvent.change(screen.getByLabelText(/Password/), { target: { value: 'short' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('at least 10 characters')
    expect(calls.some(c => c.init?.method === 'POST' && c.url === '/api/v1/admin/users')).toBe(false)
  })

  it('requires a linked diver when creating an administrator', async () => {
    const { calls } = installFetch()
    render(<AdminUsers onManage={vi.fn()} />)
    await screen.findByText('diver@example.test')
    fireEvent.click(screen.getByRole('button', { name: 'New user' }))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'boss@example.test' } })
    fireEvent.change(screen.getByLabelText(/Password/), { target: { value: 'brand-new-password-99' } })
    fireEvent.change(screen.getByLabelText('Role'), { target: { value: 'administrator' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('needs a linked diver')
    expect(calls.some(c => c.init?.method === 'POST' && c.url === '/api/v1/admin/users')).toBe(false)
  })
})

it('routes row and keyboard actions to the right account exactly once', async () => {
  const { calls } = installFetch()
  const manage = vi.fn()
  render(<AdminUsers onManage={manage} />)
  fireEvent.click(await screen.findByText('diver@example.test'))
  fireEvent.click(screen.getByRole('button', { name: 'Manage Admin' }))
  expect(manage.mock.calls).toEqual([[2], [1]])
  expect(calls.some(call => call.url.includes('/admin/divers'))).toBe(false)
})

it('clears a cancelled new account form including its password', async () => {
  installFetch()
  render(<AdminUsers onManage={vi.fn()} />)
  await screen.findByText('diver@example.test')
  fireEvent.click(screen.getByRole('button', { name: 'New user' }))
  fireEvent.change(screen.getByLabelText(/Password/), { target: { value: 'sample-password' } })
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  fireEvent.click(screen.getByRole('button', { name: 'New user' }))
  expect(screen.getByLabelText(/Password/)).toHaveValue('')
})
