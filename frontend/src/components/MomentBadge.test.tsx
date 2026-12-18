import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import MomentBadge from './MomentBadge'

it('milestones get the bright sticker, a first recording stays quiet', () => {
  render(<>
    <MomentBadge moment={{ kind: 'first_perfect', dive_code: '103B', height: '3m' }} overlay />
    <MomentBadge moment={{ kind: 'first_dive', dive_code: '107B', height: '10m' }} />
  </>)
  const perfect = screen.getByText(/103B/).closest('.moment-badge')
  const first = screen.getByText(/107B/).closest('.moment-badge')
  expect(perfect).toHaveClass('is-milestone', 'is-overlay')
  expect(perfect?.textContent).toMatch(/3 m$/)
  expect(first).toHaveClass('is-quiet')
  expect(first).not.toHaveClass('is-overlay')
})
