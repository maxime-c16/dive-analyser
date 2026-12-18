import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as triageApi from '../../services/clipTriageApi'
import DiverIdStats from './DiverIdStats'

afterEach(() => { vi.restoreAllMocks() })

describe('DiverIdStats', () => {
  it('sums up what reviewers made of automatic assignments', async () => {
    vi.spyOn(triageApi, 'getDiverIdStats').mockResolvedValue({
      assigned: 120, unreviewed: 77, confirmed: 39, changed: 1, rejected: 0, undone: 3, precision: 0.975,
    })
    render(<DiverIdStats />)
    const line = await screen.findByLabelText('DiverID')
    expect(line).toHaveTextContent('120 assigned automatically')
    expect(line).toHaveTextContent('40 reviewed')
    expect(line).toHaveTextContent('1 corrected')
    expect(line).toHaveTextContent('97.5% right')
    expect(line).toHaveTextContent('3 undone')
  })

  it('says so when nothing was assigned yet, and stays away on an error', async () => {
    vi.spyOn(triageApi, 'getDiverIdStats').mockResolvedValue({
      assigned: 0, unreviewed: 0, confirmed: 0, changed: 0, rejected: 0, undone: 0, precision: null,
    })
    const { unmount } = render(<DiverIdStats />)
    expect(await screen.findByLabelText('DiverID')).toHaveTextContent('No automatic assignment yet')
    unmount()
    vi.spyOn(triageApi, 'getDiverIdStats').mockRejectedValue(new Error('403'))
    render(<DiverIdStats />)
    await Promise.resolve()
    expect(screen.queryByLabelText('DiverID')).toBeNull()
  })
})
