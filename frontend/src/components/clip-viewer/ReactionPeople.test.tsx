import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import ReactionPeople from './ReactionPeople'
import type { Social } from './useDiveSocial'

const get = vi.hoisted(() => vi.fn())
vi.mock('../../services/api', () => ({ api: { get } }))

const social: Social = { liked: false, like_count: 0, comment_count: 0, reactions: { trou: { count: 2, mine: true } } }
const people = [
  { user_id: 7, name: 'Alex Moreau', avatar_url: null, kinds: ['trou'], at: '2026-12-01T10:00:00Z' },
  { user_id: 9, name: 'Léa Martin', avatar_url: null, kinds: ['trou', 'propre'], at: '2026-12-01T09:00:00Z' },
]

afterEach(() => { get.mockReset() })

function show(own = false) {
  return render(<MemoryRouter>
    <ReactionPeople id={42} social={social} own={own} busy={false} meId={7} onReact={vi.fn()} chips={false} />
  </MemoryRouter>)
}

it('says it is loading, then lists who reacted with what, each name a profile link', async () => {
  get.mockResolvedValue({ data: { people } })
  show()
  expect(screen.getByRole('status')).toHaveTextContent('Loading…')
  const list = await screen.findByRole('list', { name: 'Who reacted' })
  const rows = within(list).getAllByRole('listitem')
  expect(rows).toHaveLength(2)
  expect(rows[0]).toHaveTextContent('You')
  expect(within(rows[0]).queryByRole('link')).toBeNull()
  expect(within(rows[1]).getByRole('link', { name: 'Léa Martin' })).toHaveAttribute('href', '/users/9')
  expect(rows[1]).toHaveTextContent(/Un trou.*·/)
  expect(get).toHaveBeenCalledWith('/api/v1/dives/42/reactions')
})

it('invites a first reaction, or says none yet on your own dive', async () => {
  get.mockResolvedValue({ data: { people: [] } })
  const { unmount } = show()
  expect(await screen.findByText('No one has reacted yet. Go first!')).toBeInTheDocument()
  unmount()
  show(true)
  expect(await screen.findByText('No one has reacted to this dive yet.')).toBeInTheDocument()
})

it('offers a retry when the list cannot load', async () => {
  get.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ data: { people } })
  show()
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('Reactions unavailable.')
  fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }))
  expect(await screen.findByRole('list', { name: 'Who reacted' })).toBeInTheDocument()
  expect(get).toHaveBeenCalledTimes(2)
})
