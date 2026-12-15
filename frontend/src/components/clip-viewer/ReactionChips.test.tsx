import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import ReactionChips from './ReactionChips'
import { REACTIONS } from './reactionCatalog'
import type { Social } from './useDiveSocial'

const social = (reactions: Social['reactions']): Social => ({ liked: false, like_count: 0, comment_count: 0, reactions })

it('shows what the plongeon received and lets you add the same one in a tap', () => {
  const onReact = vi.fn()
  render(<ReactionChips social={social({ propre: { count: 2, mine: true }, plat_espace: { count: 1, mine: false } })} own={false} busy={false} onReact={onReact} />)
  const propre = screen.getByRole('button', { name: /Propre/ })
  expect(propre).toHaveAttribute('aria-pressed', 'true')
  expect(propre).toHaveTextContent('✨ Propre 2')
  fireEvent.click(screen.getByRole('button', { name: /Plat de l'espace/ }))
  expect(onReact).toHaveBeenCalledWith('plat_espace')
})

it('opens the whole set by group and closes after a pick', () => {
  const onReact = vi.fn()
  render(<ReactionChips social={social({})} own={false} busy={false} onReact={onReact} />)
  fireEvent.click(screen.getByRole('button', { name: '+ React' }))
  const mental = screen.getByRole('region', { name: 'Mental' })
  expect(within(mental).getAllByRole('button')).toHaveLength(6)
  expect(screen.getAllByRole('button')).toHaveLength(REACTIONS.length + 1)
  fireEvent.click(within(mental).getByRole('button', { name: /Mental de chips/ }))
  expect(onReact).toHaveBeenCalledWith('chips')
  expect(screen.queryByRole('region', { name: 'Mental' })).toBeNull()
})

it('shows the owner only what they received, without buttons', () => {
  const { rerender, container } = render(<ReactionChips social={social({ trou: { count: 3, mine: false } })} own busy={false} onReact={vi.fn()} />)
  expect(screen.queryByRole('button')).toBeNull()
  expect(screen.getByText(/Un trou/)).toHaveTextContent('🕳️ Un trou 3')
  rerender(<ReactionChips social={social({})} own busy={false} onReact={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
  rerender(<ReactionChips social={{ liked: false, like_count: 0, comment_count: 0 }} own={false} busy={false} onReact={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
})
