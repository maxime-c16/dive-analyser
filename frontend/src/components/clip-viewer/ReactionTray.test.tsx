import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ReactionTray from './ReactionTray'
import ReactionTicker, { TICKER_INTERVAL_MS } from './ReactionTicker'
import { quickReactions, recentReactions, rememberReaction } from './reactionCatalog'
import type { RecentItem, Social } from './useDiveSocial'

const social: Social = { liked: false, like_count: 0, comment_count: 0, reactions: { trou: { count: 2, mine: true } } }

beforeEach(() => localStorage.clear())
afterEach(() => { vi.useRealTimers() })

it('offers eight reactions that fit the rating, your last ones first', () => {
  expect(quickReactions('G', []).map((r) => r.kind)).toEqual(['trou', 'propre', 'hauteur', 'slay', 'valide', 'poster', 'tiktok', 'pointes'])
  expect(quickReactions('F', [])[0].kind).toBe('pont')
  rememberReaction('chips')
  rememberReaction('caca')
  expect(recentReactions()).toEqual(['caca', 'chips'])
  const kinds = quickReactions('G').map((r) => r.kind)
  expect(kinds.slice(0, 3)).toEqual(['caca', 'chips', 'trou'])
  expect(kinds).toHaveLength(8)
})

it('sends a reaction in one tap and a free word as a comment', async () => {
  const onReact = vi.fn()
  const onSay = vi.fn().mockResolvedValue(true)
  const onClose = vi.fn()
  render(<ReactionTray social={social} performance="G" busy={false} onReact={onReact} onSay={onSay} onClose={onClose} />)
  const quick = screen.getAllByRole('button', { name: /Un trou/ })[0]
  expect(quick).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getAllByRole('button', { name: /La hauteur/ })[0])
  expect(onReact).toHaveBeenCalledWith('hauteur')

  fireEvent.change(screen.getByRole('textbox', { name: 'A word' }), { target: { value: 'le soleil 🤩' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
  expect(onSay).toHaveBeenCalledWith('le soleil 🤩')
  expect(onClose).toHaveBeenCalled()
})

it('browses the whole set by group', () => {
  render(<ReactionTray social={social} performance={null} busy={false} onReact={vi.fn()} onSay={vi.fn()} onClose={vi.fn()} />)
  fireEvent.click(screen.getByRole('tab', { name: 'Mental' }))
  expect(within(screen.getByRole('tabpanel', { name: 'Mental' })).getAllByRole('button')).toHaveLength(6)
})

const recent: RecentItem[] = [
  { type: 'reaction', kind: 'trou', user_id: 2, name: 'Tom', at: '2026-12-15T10:02:00Z' },
  { type: 'comment', comment_id: 9, body: 'le soleil 🤩', user_id: 3, name: 'Jade', at: '2026-12-15T10:01:00Z' },
  { type: 'reaction', kind: 'propre', user_id: 1, name: 'Maxime', at: '2026-12-15T10:00:00Z' },
]

it('shows the latest reaction or word with its author, in turns', () => {
  vi.useFakeTimers()
  const onOpen = vi.fn()
  render(<ReactionTicker recent={recent} meId={1} onOpen={onOpen} />)
  const ticker = screen.getByRole('button')
  expect(ticker).toHaveTextContent('Tom🕳️ Un trou')
  act(() => { vi.advanceTimersByTime(TICKER_INTERVAL_MS) })
  expect(ticker).toHaveTextContent('Jade« le soleil 🤩 »')
  act(() => { vi.advanceTimersByTime(TICKER_INTERVAL_MS) })
  expect(ticker).toHaveTextContent('You✨ Propre')
  fireEvent.click(ticker)
  expect(onOpen).toHaveBeenCalledWith(recent[2])
})

it('shows nothing before anyone reacted', () => {
  const { container } = render(<ReactionTicker recent={[]} onOpen={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
})
