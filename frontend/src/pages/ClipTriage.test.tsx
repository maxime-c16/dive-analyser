import { warmNavigationData } from '../services/navigationData'
import { clearIntentData } from '../services/intentCache'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import '../i18n'
import ClipTriage from './ClipTriage'
import * as triageApi from '../services/clipTriageApi'
import { triageTelemetry } from '../services/triageTelemetry'
import type { ClipCandidate, ClipTriageSummary, TriageDiver } from '../services/clipTriageApi'

vi.mock('../navigation/mobileShellActions', () => ({
  MobileShellActions: () => null,
}))

const framesRenderedMock = vi.fn(() => true)

/** Local media in tests: every wanted preview is ready at once as `blob:<url>`, unless a test says otherwise. */
const media = vi.hoisted(() => ({
  status: new Map<string, 'ready' | 'loading' | 'missing' | 'failed' | 'remote'>(),
  wanted: [] as string[],
  retry: (_url: string) => {},
}))

vi.mock('../services/triageLocal', () => {
  const store = {
    want: (urls: readonly string[]) => { media.wanted = [...urls] },
    get: (url: string | null | undefined) => {
      if (!url) return undefined
      const status = media.status.get(url) ?? 'ready'
      return { url, status, loaded: status === 'ready' ? 10 : 4, total: 10, objectUrl: status === 'ready' ? `blob:${url}` : null, attempts: 1, waiting: false }
    },
    subscribe: () => () => {},
    version: () => 0,
    wake: () => {},
    retry: (url: string) => media.retry(url),
    dispose: () => {},
  }
  return {
    triageLocal: () => ({ userId: 0, media: store, outbox: null }),
    useStoreVersion: () => 0,
    useWantedMedia: (target: typeof store | null, urls: readonly string[]) => target?.want(urls),
    resetTriageLocal: () => {},
  }
})

vi.mock('../components/session-video/playability', () => ({
  canDecode: async () => false,
  framesRendered: () => framesRenderedMock(),
}))

const sampleSummary: ClipTriageSummary = {
  can_manage: true,
  pending_count: 2,
  incomplete_count: 1,
  extracting_count: 0,
  published_count: 0,
  rejected_count: 0,
  sessions: [
    { session_id: 118, date: '2026-11-25', title: 'Entraînement mer. 18h', pending: 2, incomplete: 1, extracting: 0, published: 0, rejected: 0 },
  ],
}

const sampleDivers: TriageDiver[] = [
  { id: 1, display_name: 'Maxime', is_own: true, has_account: true, suggested: true },
  { id: 2, display_name: 'Léo', is_own: false, has_account: true, suggested: true },
]

function makeCandidate(id: number, start_s: number, overrides: Partial<ClipCandidate> = {}): ClipCandidate {
  return {
    id,
    session_video_id: 42,
    session_id: 118,
    session_date: '2026-11-25',
    session_title: 'Entraînement mer. 18h',
    video_filename: 'IMG_2651.MOV',
    video_duration_seconds: 1800,
    video_codec_string: 'hvc1.2.4.L123.B0',
    video_audio_codec_string: 'mp4a.40.2',
    video_color_transfer: 'bt709',
    video_play_url: '/api/v1/session-videos/42/play',
    video_download_url: '/api/v1/session-videos/42/download',
    video_poster_url: '/api/v1/session-videos/42/images/poster',
    start_s,
    end_s: start_s + 12,
    trimmed_start_s: null,
    trimmed_end_s: null,
    effective_start_s: start_s,
    effective_end_s: start_s + 12,
    duration_s: 12,
    confidence: 0.94,
    detector_label: null,
    detector_name: 'core_detection',
    detector_version: 'v1.4',
    triage_status: 'pending',
    reject_reason: null,
    skipped_at: null,
    diver_id: null,
    diver_name: null,
    dive_code: null,
    height: null,
    performance: null,
    phase1_performance: null,
    phase2_performance: null,
    notes: null,
    visibility: 'private',
    metadata_complete: false,
    publish_requested: false,
    extraction_status: 'none',
    extraction_error: null,
    cut_revision: 1,
    dive_id: null,
    published_at: null,
    updated_at: '2026-11-25T18:10:00Z',
    ...overrides,
  }
}

/** The player scrubber spans the active clip, so its start identifies which clip is on screen. */
function clipScrubber() {
  return screen.getByRole('slider', { name: /./ })
}

async function expectActiveClip(startS: number) {
  await waitFor(() => expect(clipScrubber()).toHaveAttribute('min', String(startS)))
}

describe('ClipTriage fast workflow', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(triageApi, 'getSessionLikeness').mockResolvedValue({
      rule: { score: 0.4, margin: 0.4, nearest: 3, least: 2 }, clips: [], similarity: '',
    })
    // These cases cover the classic phone layout; the step bar has its own tests below.
    window.localStorage.setItem('triage.detailsLayout', 'classic')
    media.status.clear()
    media.wanted = []
    framesRenderedMock.mockReturnValue(true)
    vi.spyOn(triageApi, 'readyTriagePreviews').mockResolvedValue([])
    vi.spyOn(triageApi, 'getClipTriageSummary').mockResolvedValue(sampleSummary)
    vi.spyOn(triageApi, 'getClipTriageReviewPace').mockResolvedValue({ pending: { mobile: 10, desktop: 10 } })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120), makeCandidate(11, 240)],
      has_more: false,
      next_offset: null,
      divers: sampleDivers,
    })
  })

  it('uses the warmed pending queue once, then fetches fresh candidates on return', async () => {
    onTestFinished(clearIntentData)
    warmNavigationData('/triage', 'all')
    const first = render(<MemoryRouter><ClipTriage /></MemoryRouter>)
    await expectActiveClip(120)
    expect(triageApi.listClipTriageCandidates).toHaveBeenCalledTimes(1)
    expect(triageApi.getClipTriageSummary).toHaveBeenCalledTimes(1)
    first.unmount()
    render(<MemoryRouter><ClipTriage /></MemoryRouter>)
    await expectActiveClip(120)
    expect(triageApi.listClipTriageCandidates).toHaveBeenCalledTimes(2)
  })

  it('autoadvances on reject with serialized undo and supports 1-tap express keep without fabricating height', async () => {
    const order: string[] = []
    let resolveReject!: (val: ClipCandidate) => void
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation((id, patch) => {
      if (id === 10 && patch.triage_status === 'rejected') {
        order.push('reject-start')
        return new Promise<ClipCandidate>((res) => {
          resolveReject = (v) => {
            order.push('reject-end')
            res(v)
          }
        })
      }
      order.push(`patch-${id}-${patch.triage_status ?? 'draft'}`)
      return Promise.resolve({
        ...makeCandidate(id, id === 10 ? 120 : 240),
        triage_status: (patch.triage_status ?? 'pending') as ClipCandidate['triage_status'],
        diver_id: patch.diver_id ?? null,
      })
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    await expectActiveClip(120)

    // Reject starts (held in flight); immediately clicking Undo must wait for reject to finish first!
    await user.click(screen.getByRole('button', { name: /Rejeter|Reject/i }))
    await expectActiveClip(240)
    await user.click(screen.getByRole('button', { name: /Annuler|Undo/i }))
    expect(order).toEqual(['reject-start'])

    resolveReject(makeCandidate(10, 120, { triage_status: 'rejected' }))
    await waitFor(() => {
      expect(order).toEqual(['reject-start', 'reject-end', 'patch-10-pending'])
    })
    await expectActiveClip(120)

    // Turn on 1-tap express mode -> single click on Léo keeps without fabricating 3m height or trimmed bounds!
    await user.click(screen.getByRole('button', { name: /1-tap/i }))
    await user.click(screen.getByRole('button', { name: /Léo/i }))
    await expectActiveClip(240)
    const keepCall = patchSpy.mock.calls.find((c) => c[0] === 10 && c[1].triage_status === 'kept')
    expect(keepCall).toBeTruthy()
    expect(keepCall?.[1].diver_id).toBe(2)
    expect(keepCall?.[1].height).toBeUndefined()
    expect(keepCall?.[1].trimmed_start_s).toBeUndefined()
    expect(keepCall?.[1].confirm_publish).toBe(false)
  })

  it('assigns first, merges detail autosaves, and only publishes on explicit confirmation', async () => {
    let candidate = makeCandidate(10, 120)
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => ({
      items: [candidate], has_more: false, next_offset: null, divers: sampleDivers,
    }))
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (_, patch) => {
      candidate = { ...candidate, ...patch, diver_name: 'Maxime', publish_requested: patch.confirm_publish === true }
      return candidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)

    await user.click(await screen.findByRole('button', { name: 'Maxime' }))
    expect(screen.queryByPlaceholderText('103B')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Assign & next/i }))
    await user.click(await screen.findByRole('tab', { name: /Dive details/i }))
    await screen.findByRole('combobox', { name: 'Apparatus and height' })
    expect(screen.queryByRole('button', { name: 'Complete' })).not.toBeInTheDocument()

    expect(screen.queryByRole('button', { name: 'Clip options' })).not.toBeInTheDocument()
    expect(screen.getByPlaceholderText('Note / feedback…')).toBeInTheDocument()
    await user.selectOptions(screen.getByRole('combobox', { name: 'Apparatus and height' }), 'platform:3m')
    await user.click(screen.getByRole('button', { name: 'G' }))
    await waitFor(() => expect(patchSpy).toHaveBeenCalledTimes(2), { timeout: 1500 })
    expect(patchSpy).toHaveBeenNthCalledWith(2, 10, expect.objectContaining({
      height: '3m', platform_type: 'platform', performance: 'G',
    }))
    expect(patchSpy.mock.calls[1][1].confirm_publish).toBeUndefined()

    const code = screen.getByRole('combobox', { name: 'Dive code' })
    await user.type(code, '999C')
    await user.click(screen.getByRole('button', { name: 'Fix dive code' }))
    expect(code).toHaveFocus()
    expect(code).toHaveAccessibleDescription(/Code not recognized/)
    expect(patchSpy.mock.calls.some(([, patch]) => patch.confirm_publish)).toBe(false)
    await user.clear(code)
    await user.type(code, '020C')
    await user.click(screen.getByRole('button', { name: /Publish dive/i }))
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({
      dive_code: '020C', height: '3m', platform_type: 'platform', performance: 'G', confirm_publish: true,
    })))
  })

  it('promotes a keyboard autocomplete pick to a recent pill and assigns independent dives or a synchro pair', async () => {
    const elise = { id: 90, display_name: 'Élise', is_own: false, has_account: false, suggested: false }
    vi.spyOn(triageApi, 'listClipTriageDivers').mockResolvedValue({
      items: [elise], total: 1, has_more: false, next_offset: null,
    })
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
      ...makeCandidate(id, id === 10 ? 120 : 240), ...patch,
    }))
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)

    await user.click(await screen.findByRole('button', { name: 'Clip options' }))
    await user.click(screen.getByRole('button', { name: 'Multiple dives' }))
    const pills = within(screen.getByRole('group', { name: 'Diver' }))
    const namesBeforePick = pills.getAllByRole('button').map((button) => button.textContent)
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    expect(pills.getAllByRole('button').map((button) => button.textContent)).toEqual(namesBeforePick)
    expect(screen.getByRole('button', { name: /Assign & next/i })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '+ Other' }))
    const search = screen.getByRole('combobox', { name: /Search for a diver/i })
    await user.type(search, 'elise')
    await screen.findByRole('option', { name: 'Élise' })
    await user.keyboard('{ArrowDown}{Enter}')
    expect(screen.getByRole('button', { name: 'Élise' })).toHaveAttribute('aria-pressed', 'true')
    expect(pills.getAllByRole('button').map((button) => button.textContent)).toEqual([...namesBeforePick, 'Élise'])
    await user.click(screen.getByRole('button', { name: /Assign & next/i }))
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({
      diver_id: 1, additional_diver_ids: [90], sync_partner_id: null, confirm_publish: false,
    })))

    await user.click(await screen.findByRole('button', { name: 'Clip options' }))
    await user.click(screen.getByRole('button', { name: 'Synchro' }))
    await user.click(screen.getByRole('button', { name: 'Élise' }))
    await user.click(screen.getByRole('button', { name: 'Léo' }))
    expect(screen.getByRole('button', { name: 'Maxime' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: /Assign & next/i }))
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(11, expect.objectContaining({
      diver_id: 90, sync_partner_id: 2, confirm_publish: false,
    })))
  })

  it('uses keyset cursor for pending refill and ignores shortcuts on focused buttons/repeat', async () => {
    const listSpy = vi.spyOn(triageApi, 'listClipTriageCandidates')
      .mockResolvedValueOnce({
        items: [makeCandidate(10, 120)],
        has_more: true,
        next_offset: 50,
        next_cursor: 'cur-page-2',
        divers: sampleDivers,
      })
      .mockResolvedValueOnce({
        items: [makeCandidate(51, 600)],
        has_more: false,
        next_offset: null,
        next_cursor: null,
        divers: sampleDivers,
      })
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(makeCandidate(10, 120))

    render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    await expectActiveClip(120)
    // Pending refill MUST use keyset cursor (never drifting offset or capped exclude_ids!)
    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith(
        expect.objectContaining({ tab: 'pending', cursor: 'cur-page-2' }),
        expect.any(AbortSignal),
      )
    })

    const rejectBtn = screen.getByRole('button', { name: /Rejeter|Reject/i })
    rejectBtn.focus()
    fireEvent.keyDown(rejectBtn, { key: 'x' })
    fireEvent.keyDown(window, { key: 'x', repeat: true })
    expect(patchSpy).not.toHaveBeenCalled()
  })

  it('rolls back cleanly when keep fails on server', async () => {
    vi.spyOn(triageApi, 'patchClipCandidate').mockRejectedValueOnce(new Error('network error'))

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    await expectActiveClip(120)
    await user.click(screen.getByRole('button', { name: /1-tap/i }))
    await user.click(screen.getByRole('button', { name: /Maxime/i }))

    // Rolls back to clip #10, shows alert, and clears stale Undo toast
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(clipScrubber()).toHaveAttribute('min', '120')
    expect(screen.queryByRole('button', { name: /Annuler|Undo/i })).not.toBeInTheDocument()
  })

  it('sends confirm_publish: false on Undo from incomplete tab and fetches direct clip when beyond page 1', async () => {
    const keptDraft = makeCandidate(99, 300, {
      triage_status: 'kept',
      diver_id: 1,
      diver_name: 'Maxime',
      dive_code: '103B',
      height: '3m',
      performance: 'G',
      metadata_complete: true,
      publish_requested: false,
      extraction_status: 'extracting',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [],
      has_more: false,
      next_offset: null,
      divers: sampleDivers,
    })
    vi.spyOn(triageApi, 'getClipTriageCandidate').mockResolvedValue(keptDraft)
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(keptDraft)

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage?tab=incomplete&clip=99']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    // Loaded directly even though page 1 list was empty!
    expect(await screen.findByRole('button', { name: 'Change diver (Maxime)' })).toBeInTheDocument()
    expect(screen.getByRole('slider')).toHaveAttribute('min', '300')

    // Click Publish -> then Undo -> MUST send confirm_publish: false to revoke publish confirmation!
    await user.click(screen.getByRole('button', { name: /Publier|Publish/i }))
    const undoBtn = await screen.findByRole('button', { name: /Annuler|Undo/i })
    await user.click(undoBtn)

    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(99, { triage_status: 'kept', confirm_publish: false })
    })
  })

  it('refills the assignment queue while the download buffer still has a full lookahead', async () => {
    const queuedClips = Array.from({ length: 17 }, (_, index) => makeCandidate(index + 1, (index + 1) * 30))
    const listSpy = vi.spyOn(triageApi, 'listClipTriageCandidates')
      .mockResolvedValueOnce({
        items: queuedClips,
        has_more: true,
        next_offset: 50,
        next_cursor: 'cur-skip-2',
        divers: sampleDivers,
      })
      .mockResolvedValueOnce({
        items: [makeCandidate(70, 3000)],
        has_more: false,
        next_offset: null,
        next_cursor: null,
        divers: sampleDivers,
      })
    vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(queuedClips[0])

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    await expectActiveClip(30)
    expect(listSpy).toHaveBeenCalledTimes(1)

    await user.click(screen.getByRole('button', { name: 'Ignore' }))
    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledTimes(2)
    })
  })

  it('restores an ignore that fails, advances empty queues after saving, and offers a way to finish', async () => {
    const ignored = makeCandidate(9, 60, { skipped_at: '2026-11-25T18:00:00Z' })
    const pending = makeCandidate(10, 120)
    const details = makeCandidate(11, 240, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', dive_code: '030C',
      height: '3m', platform_type: 'platform', performance: 'G',
    })
    const list = (items: ClipCandidate[]) => ({ items, has_more: false, next_offset: null, divers: sampleDivers })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async ({ tab }) => (
      list(tab === 'pending' ? [ignored, pending] : tab === 'incomplete' ? [details] : [ignored])
    ))
    let confirmIgnore!: (candidate: ClipCandidate) => void
    const savedIgnore = new Promise<ClipCandidate>((resolve) => { confirmIgnore = resolve })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate')
      .mockRejectedValueOnce(new Error('Connection failed'))
      .mockReturnValueOnce(savedIgnore)
      .mockResolvedValueOnce({ ...details, dive_id: 100, extraction_status: 'published' })

    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(120)
    await user.click(screen.getByRole('button', { name: 'Ignore' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(clipScrubber()).toHaveAttribute('min', '120')
    await user.click(screen.getByRole('button', { name: 'Ignore' }))
    expect(screen.getAllByRole('tab')[0]).toHaveAttribute('aria-selected', 'true')
    await act(async () => confirmIgnore({ ...pending, skipped_at: '2026-11-25T18:10:00Z' }))
    expect(await screen.findByRole('button', { name: 'Publish dive' })).toBeInTheDocument()
    expect(screen.getAllByRole('tab')[1]).toHaveAttribute('aria-selected', 'true')
    await user.click(screen.getByRole('button', { name: 'Publish dive' }))
    expect(await screen.findByRole('link', { name: 'Finish triage' })).toHaveAttribute('href', '/dives')
    expect(screen.getAllByRole('tab')[2]).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByText('Ignored')).toBeInTheDocument()
    expect(patch).toHaveBeenNthCalledWith(2, 10, { skip: true })
    expect(patch).toHaveBeenNthCalledWith(3, 11, expect.objectContaining({ confirm_publish: true }))
  })

  it('clears Undo toast on tab switch so a pending reject can never open in incomplete', async () => {
    vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(
      makeCandidate(10, 120, { triage_status: 'rejected' }),
    )
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async (params) => {
      if (params.tab === 'incomplete') {
        return {
          items: [
            makeCandidate(80, 500, {
              triage_status: 'kept',
              diver_id: 1,
              diver_name: 'Maxime',
              extraction_status: 'ready',
            }),
          ],
          has_more: false,
          next_offset: null,
          next_cursor: null,
          divers: sampleDivers,
        }
      }
      return {
        items: [makeCandidate(10, 120), makeCandidate(11, 240)],
        has_more: false,
        next_offset: null,
        next_cursor: null,
        divers: sampleDivers,
      }
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    await expectActiveClip(120)
    await user.click(screen.getByRole('button', { name: /Rejeter|Reject/i }))
    expect(await screen.findByRole('button', { name: /Annuler|Undo/i })).toBeInTheDocument()

    // Switch to Incomplete tab -> Undo toast MUST disappear immediately!
    const incompleteTab = screen.getAllByRole('tab')[1]
    await user.click(incompleteTab)
    await waitFor(() => expect(screen.getByRole('slider')).toHaveAttribute('min', '500'))
    expect(screen.queryByRole('button', { name: /Annuler|Undo/i })).not.toBeInTheDocument()
  })

  it('continues the grouped player across pages and offers completion on ready recent clips', async () => {
    const listSpy = vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async (params) => {
      if (params.tab === 'recent') {
        return {
          items: [
            makeCandidate(300, 900, {
              triage_status: 'kept',
              diver_id: 1,
              diver_name: 'Maxime',
              dive_code: '103B',
              height: '3m',
              performance: 'G',
              metadata_complete: true,
              publish_requested: true,
              extraction_status: 'ready',
              dive_id: null,
            }),
          ],
          has_more: false,
          next_offset: null,
          next_cursor: null,
          divers: sampleDivers,
        }
      }
      if (!params.cursor) {
        return {
          items: [makeCandidate(101, 60, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' })],
          has_more: true,
          next_offset: 50,
          next_cursor: 'inc-cur-2',
          divers: sampleDivers,
        }
      }
      if (params.cursor === 'inc-cur-2') {
        return {
          items: [makeCandidate(151, 300, { triage_status: 'kept', diver_id: 2, diver_name: 'Léo' })],
          has_more: false,
          next_offset: null,
          next_cursor: null,
          divers: sampleDivers,
        }
      }
      return { items: [], has_more: false, next_offset: null, next_cursor: null, divers: sampleDivers }
    })
    vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(
      makeCandidate(101, 60, { triage_status: 'kept', diver_id: 1 }),
    )

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage?tab=incomplete']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    await waitFor(() => expect(screen.getByRole('slider')).toHaveAttribute('min', '60'))
    expect(screen.queryByRole('button', { name: 'Complete' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Save draft' }))
    await waitFor(() => expect(screen.getByRole('slider')).toHaveAttribute('min', '300'))
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ tab: 'incomplete', group_by_diver: true, cursor: 'inc-cur-2' }),
      expect.any(AbortSignal),
    )

    // Switch to Recent -> ready unpublished clip MUST still offer Complete action!
    const recentTab = screen.getAllByRole('tab')[2]
    await user.click(recentTab)
    expect(await screen.findByRole('button', { name: /Compléter|Complete/i })).toBeInTheDocument()
  })

  it.each(['published', 'extracting', 'publishes while editing'] as const)('corrects a kept dive from Recent (%s)', async (status) => {
    const published = status === 'published'
    const candidate = makeCandidate(300, 900, {
      triage_status: 'kept',
      diver_id: 1,
      diver_name: 'Maxime',
      dive_code: '020C',
      height: '3m',
      platform_type: 'platform',
      performance: 'G',
      metadata_complete: true,
      publish_requested: true,
      extraction_status: published ? 'published' : 'extracting',
      dive_id: published ? 123 : null,
      can_edit_published_details: published,
    })
    const list = () => ({ items: [candidate], has_more: false, next_offset: null, divers: sampleDivers })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => list())
    const direct = vi.spyOn(triageApi, 'getClipTriageCandidate').mockResolvedValue(candidate)
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (_, updates) => {
      if (status === 'publishes while editing' && updates.published_dive_id == null) {
        candidate.dive_id = 123
        candidate.can_edit_published_details = true
        candidate.extraction_status = 'published'
        throw { response: { status: 409 } }
      }
      Object.assign(candidate, updates)
      return candidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage?tab=recent']}><ClipTriage /></MemoryRouter>)

    await user.click(await screen.findByRole('button', { name: 'Edit dive' }))
    const code = await screen.findByRole('combobox', { name: 'Dive code' })
    expect(direct).toHaveBeenCalledWith(300, expect.any(AbortSignal))
    expect(code).toHaveValue('020C')
    expect(screen.getByRole('tab', { name: 'Recent' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByRole('button', { name: 'Reject' })).not.toBeInTheDocument()
    await user.clear(code)
    await user.type(code, '030C')
    expect(patch).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    expect(await screen.findByRole('button', { name: 'Edit dive' })).toBeInTheDocument()
    expect(screen.getByText(/030C/)).toBeInTheDocument()
    if (status === 'extracting') {
      expect(patch).toHaveBeenLastCalledWith(300, expect.objectContaining({ dive_code: '030C', confirm_publish: true }))
    } else {
      expect(patch).toHaveBeenLastCalledWith(300, { published_dive_id: 123, dive_code: '030C' })
    }
  })

  it('resets loadingMore across tab switch during pending refill and guards delayed restore on Recent', async () => {
    let resolvePendingRefill!: (val: Awaited<ReturnType<typeof triageApi.listClipTriageCandidates>>) => void
    let resolveRestore!: (val: ClipCandidate) => void

    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation((params) => {
      if (params.tab === 'pending' && !params.cursor) {
        return Promise.resolve({
          items: [makeCandidate(10, 60)],
          has_more: true,
          next_offset: 50,
          next_cursor: 'pending-cur-2',
          divers: sampleDivers,
        })
      }
      if (params.tab === 'pending' && params.cursor === 'pending-cur-2') {
        return new Promise((res) => {
          resolvePendingRefill = res
        })
      }
      if (params.tab === 'incomplete' && !params.cursor) {
        return Promise.resolve({
          items: [makeCandidate(200, 120, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' })],
          has_more: true,
          next_offset: 50,
          next_cursor: 'inc-cur-2',
          divers: sampleDivers,
        })
      }
      if (params.tab === 'incomplete' && params.cursor === 'inc-cur-2') {
        return Promise.resolve({
          items: [makeCandidate(201, 240, { triage_status: 'kept', diver_id: 2, diver_name: 'Léo' })],
          has_more: false,
          next_offset: null,
          next_cursor: null,
          divers: sampleDivers,
        })
      }
      return Promise.resolve({
        items: [makeCandidate(300, 480, { triage_status: 'rejected' })],
        has_more: false,
        next_offset: null,
        next_cursor: null,
        divers: sampleDivers,
      })
    })
    vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation((id) => (
      id === 300
        ? new Promise<ClipCandidate>((res) => { resolveRestore = res })
        : Promise.resolve(makeCandidate(id, 120, { triage_status: 'kept', diver_id: 1 }))
    ))

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    // Pending loads 1 clip and triggers auto-refill (still in flight). Switch to Incomplete!
    await expectActiveClip(60)
    await user.click(screen.getAllByRole('tab')[1])

    await waitFor(() => expect(screen.getByRole('slider')).toHaveAttribute('min', '120'))

    // A late pending response must not interrupt the grouped details queue.
    resolvePendingRefill({
      items: [makeCandidate(11, 90)],
      has_more: false,
      next_offset: null,
      next_cursor: null,
      divers: sampleDivers,
    })
    await user.click(screen.getByRole('button', { name: 'Save draft' }))
    await waitFor(() => expect(screen.getByRole('slider')).toHaveAttribute('min', '240'))

    // Switch to Recent, click Restore (delayed), then immediately switch back to Incomplete!
    await user.click(screen.getAllByRole('tab')[2])
    const restoreBtn = await screen.findByRole('button', { name: /Remettre en tri|Move back to triage/i })
    await user.click(restoreBtn)
    await user.click(screen.getAllByRole('tab')[1])
    await waitFor(() => expect(screen.getByRole('slider')).toHaveAttribute('min', '120'))

    // Delayed restore settles -> MUST NOT overwrite Incomplete with Recent items!
    resolveRestore(makeCandidate(300, 480, { triage_status: 'pending' }))
    await waitFor(() => {
      expect(screen.getByRole('slider')).toHaveAttribute('min', '120')
      expect(screen.queryByRole('slider')?.getAttribute('min')).not.toBe('480')
    })
  })

  it('recovers a stalled seek when the next dive uses the same recording', async () => {
    const first = makeCandidate(10, 60, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', detection_s: 67,
    })
    const next = makeCandidate(11, 595, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', detection_s: 604,
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [first, next], has_more: false, next_offset: null, divers: sampleDivers,
    })
    vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(first)
    vi.spyOn(triageApi, 'getClipTriageCandidate').mockResolvedValue(next)
    const { container } = render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

    const video = container.querySelector('video') ?? await waitFor(() => {
      const element = container.querySelector('video')
      expect(element).not.toBeNull()
      return element!
    })
    Object.defineProperties(video, {
      paused: { configurable: true, value: false },
      readyState: { configurable: true, value: 3 },
      seeking: { configurable: true, writable: true, value: false },
    })
    fireEvent.loadedMetadata(video)
    expect(video.currentTime).toBe(65)
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: 'Unmute' }))
    expect(video.muted).toBe(false)
    expect(container.querySelector('video')).toBe(video)
    expect(video.currentTime).toBe(65)
    await user.click(screen.getByRole('button', { name: 'Mute' }))
    expect(video.muted).toBe(true)
    expect(video.currentTime).toBe(65)

    vi.useFakeTimers()
    try {
      await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Save draft' })))
      expect(screen.getByRole('slider')).toHaveAttribute('min', '602')
      expect(container.querySelector('video')).toBe(video)
      expect(video.currentTime).toBe(602)
      Object.defineProperty(video, 'seeking', { configurable: true, value: true })
      fireEvent.seeking(video)
      act(() => vi.advanceTimersByTime(4500))
      const recoveryVideo = container.querySelector('video')!
      expect(recoveryVideo).not.toBe(video)
      expect(recoveryVideo.src).toContain('r=1')
      fireEvent.loadedMetadata(recoveryVideo)
      expect(recoveryVideo.currentTime).toBe(602)

      // Rapid errors exhaust only this dive's retry budget and can be retried manually.
      for (let i = 0; i < 3; i += 1) fireEvent.error(container.querySelector('video')!)
      expect(screen.getByRole('alert')).toHaveTextContent('Clip playback stalled.')
      const failedVideo = container.querySelector('video')!
      const play = vi.spyOn(HTMLMediaElement.prototype, 'play')
      fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      const restarted = container.querySelector('video')!
      expect(restarted).not.toBe(failedVideo)
      expect(restarted.src).not.toBe(video.src)
      expect(restarted.currentTime).toBe(602)
      expect(play.mock.instances).toContain(restarted)
    } finally {
      vi.useRealTimers()
    }
  })

  it('never restarts a buffering clip from a tap: the tap pauses, and Play only shows once it is paused', async () => {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, {
        detection_s: 128, preview_url: '/api/v1/clip-triage/candidates/10/preview', preview_start_s: 120, preview_end_s: 132,
      })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    const pause = vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    const video = container.querySelector('video')!
    expect(video.getAttribute('src')).toBe('blob:/api/v1/clip-triage/candidates/10/preview')
    fireEvent.loadedMetadata(video)
    Object.defineProperty(video, 'paused', { configurable: true, value: false })
    fireEvent.waiting(video)
    expect(screen.queryByRole('button', { name: 'Play' })).not.toBeInTheDocument()

    fireEvent.click(video)
    expect(pause).toHaveBeenCalled()
    expect(container.querySelector('video')).toBe(video)
    expect(video.getAttribute('src')).toBe('blob:/api/v1/clip-triage/candidates/10/preview')
    Object.defineProperty(video, 'paused', { configurable: true, value: true })
    const callsBefore = play.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Play' }))
    expect(play.mock.calls.length).toBe(callsBefore + 1)
    expect(container.querySelector('video')).toBe(video)
  })

  it('shows download progress instead of a play button while a clip is still loading', async () => {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    const url = '/api/v1/clip-triage/candidates/10/preview'
    media.status.set(url, 'loading')
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128, preview_url: url, preview_start_s: 120, preview_end_s: 132 })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    expect(container.querySelector('.triage-media-wait')).toHaveTextContent('Loading 40%')
    expect(screen.queryByRole('button', { name: 'Play' })).not.toBeInTheDocument()
    expect(container.querySelector('video')!.getAttribute('src')).toBeNull()
  })

  it('on a computer, keeps Play disabled until the clip has downloaded', async () => {
    const url = '/api/v1/clip-triage/candidates/10/preview'
    media.status.set(url, 'loading')
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128, preview_url: url, preview_start_s: 120, preview_end_s: 132 })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    expect(container.querySelector('video')!.getAttribute('src')).toBeNull()
    expect(screen.getByRole('button', { name: 'Play' })).toBeDisabled()
  })

  it('on a phone, streams a preview kept in remote storage through its own route', async () => {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    const url = '/api/v1/clip-triage/candidates/10/preview'
    media.status.set(url, 'remote')
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128, preview_url: url, preview_start_s: 120, preview_end_s: 132 })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    expect(container.querySelector('video')!.getAttribute('src')).toContain(url)
    expect(container.querySelector('.triage-media-wait')).toBeNull()
  })

  it('on a phone, plays available previews first and seeks the original for the deferred clip without skipping it', async () => {
    vi.stubGlobal('matchMedia', vi.fn(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    const pending = makeCandidate(10, 120, { detection_s: 128 })
    const ready = makeCandidate(11, 240, {
      detection_s: 245, preview_url: '/preview/11', preview_start_s: 240, preview_end_s: 252,
    })
    vi.mocked(triageApi.listClipTriageCandidates).mockResolvedValue({
      items: [pending, ready], has_more: false, next_offset: null, divers: sampleDivers,
    })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(ready)
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    const { container } = render(<MemoryRouter><ClipTriage /></MemoryRouter>)
    await expectActiveClip(244)
    expect(container.querySelector('video')).toHaveAttribute('src', 'blob:/preview/11')
    expect(patch).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Ignore' }))
    await expectActiveClip(127)
    const video = container.querySelector('video')!
    expect(video).toHaveAttribute('src', pending.video_play_url)
    expect(container.querySelector('.triage-media-wait')).toBeNull()
    fireEvent.loadedMetadata(video)
    expect(video.currentTime).toBe(127)
    expect(patch.mock.calls.map(([id]) => id)).toEqual([11])
  })

  it('on a phone with data saver, keeps the session original opt-in', async () => {
    vi.stubGlobal('navigator', { onLine: true, connection: { saveData: true } })
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128 })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    expect(container.querySelector('video')!.getAttribute('src')).toBeNull()
    expect(screen.getByText('Preview being prepared')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Play the original video' }))
    expect(container.querySelector('video')!.getAttribute('src')).toBe('/api/v1/session-videos/42/play')
  })

  it('on a phone, swaps a preview link the server dropped for the current one, once, without the original', async () => {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    const stale = '/api/v1/clip-triage/candidates/10/preview?w=120000-132000-v3'
    const fresh = '/api/v1/clip-triage/candidates/10/preview?w=116000-132000-v3'
    media.status.set(stale, 'missing')
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128, preview_url: stale, preview_start_s: 120, preview_end_s: 132 })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const read = vi.spyOn(triageApi, 'getClipTriageCandidate').mockResolvedValue(makeCandidate(10, 120, {
      detection_s: 128, preview_url: fresh, preview_start_s: 116, preview_end_s: 132,
    }))
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    const video = () => container.querySelector('video')!
    await waitFor(() => expect(video().getAttribute('src')).toBe(`blob:${fresh}`))
    expect(read).toHaveBeenCalledTimes(1)
    // Seconds come with the new file: source 127 is 11 s into the 116-132 preview.
    Object.defineProperty(video(), 'currentTime', { configurable: true, writable: true, value: 0 })
    fireEvent.loadedMetadata(video())
    expect(video().currentTime).toBe(11)
  })

  it('on a phone, bounds the wait for a replacement preview even if the server still names the old one', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    const url = '/api/v1/clip-triage/candidates/10/preview?w=120000-132000-v3'
    media.status.set(url, 'missing')
    const candidate = makeCandidate(10, 120, { detection_s: 128, preview_url: url, preview_start_s: 120, preview_end_s: 132 })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [candidate, makeCandidate(11, 240)], has_more: false, next_offset: null, divers: sampleDivers,
    })
    const read = vi.spyOn(triageApi, 'getClipTriageCandidate').mockResolvedValue(candidate)
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('Preview unavailable')).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(800) })
    expect(read).toHaveBeenCalledTimes(1)
    expect(container.querySelector('video')).toHaveAttribute('src', candidate.video_play_url)
  })

  it('refreshes current and upcoming previews together within one second and keeps playback during download', async () => {
    vi.stubGlobal('matchMedia', vi.fn(() => ({
      matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    media.status.set('/preview/10', 'loading')
    const read = vi.mocked(triageApi.readyTriagePreviews).mockResolvedValue([
      { id: 10, preview_url: '/preview/10', preview_start_s: 120, preview_end_s: 132 },
      { id: 11, preview_url: '/preview/11', preview_start_s: 240, preview_end_s: 252 },
    ])
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const { container } = render(<MemoryRouter><ClipTriage /></MemoryRouter>)
      await expectActiveClip(120)
      const original = container.querySelector('video')
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
      expect(read).toHaveBeenCalledWith([10, 11], expect.any(AbortSignal))
      expect(media.wanted).toEqual(['/preview/10', '/preview/11'])
      expect(container.querySelector('video')).toBe(original)
      expect(container.querySelector('video[aria-hidden="true"]')).toHaveAttribute('src', 'blob:/preview/11')
      media.status.set('/preview/10', 'ready')
      fireEvent.playing(original!)
      expect(container.querySelector('video')).toHaveAttribute('src', 'blob:/preview/10')
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
      expect(read).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('recovers an unexpected native pause even when the decoder reports buffered data', async () => {
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128 })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const { container, unmount } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    const video = container.querySelector('video')!
    Object.defineProperty(video, 'readyState', { configurable: true, value: 3 })
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'hidden', 'get')
    try {
      fireEvent.loadedMetadata(video)
      hidden.mockReturnValue(true)
      fireEvent(document, new Event('visibilitychange'))
      hidden.mockReturnValue(false)
      fireEvent(document, new Event('visibilitychange'))
      fireEvent.pause(video)
      act(() => vi.advanceTimersByTime(4500))
      expect(container.querySelector('video')).not.toBe(video)
    } finally {
      unmount()
      vi.useRealTimers()
    }
  })

  it('keeps a short loop alive while decoded frames arrive without timeupdate events', async () => {
    let presentFrame: VideoFrameRequestCallback | undefined
    const prototype = HTMLVideoElement.prototype
    const originalRequest = Object.getOwnPropertyDescriptor(prototype, 'requestVideoFrameCallback')
    const originalCancel = Object.getOwnPropertyDescriptor(prototype, 'cancelVideoFrameCallback')
    Object.defineProperties(prototype, {
      requestVideoFrameCallback: {
        configurable: true,
        value: (callback: VideoFrameRequestCallback) => { presentFrame = callback; return 1 },
      },
      cancelVideoFrameCallback: { configurable: true, value: () => { presentFrame = undefined } },
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128 })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const { container, unmount } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    try {
      await expectActiveClip(127)
      const video = container.querySelector('video')!
      Object.defineProperties(video, {
        paused: { configurable: true, value: false },
        readyState: { configurable: true, value: 3 },
      })
      fireEvent.loadedMetadata(video)

      vi.useFakeTimers()
      fireEvent.playing(video)
      fireEvent.click(screen.getByRole('button', { name: 'Pause' }))
      fireEvent.pause(video)
      act(() => vi.advanceTimersByTime(5000))
      expect(container.querySelector('video')).toBe(video)
      fireEvent.click(screen.getByRole('button', { name: 'Play' }))
      fireEvent.play(video)
      for (let second = 0; second < 6; second += 1) {
        act(() => vi.advanceTimersByTime(1000))
        act(() => presentFrame!(second * 1000, { mediaTime: 127 + (second % 2) } as VideoFrameCallbackMetadata))
      }
      expect(container.querySelector('video')).toBe(video)
      act(() => vi.advanceTimersByTime(4500))
      expect(container.querySelector('video')?.src).toContain('r=1')
    } finally {
      vi.useRealTimers()
      unmount()
      if (originalRequest) Object.defineProperty(prototype, 'requestVideoFrameCallback', originalRequest)
      else Reflect.deleteProperty(prototype, 'requestVideoFrameCallback')
      if (originalCancel) Object.defineProperty(prototype, 'cancelVideoFrameCallback', originalCancel)
      else Reflect.deleteProperty(prototype, 'cancelVideoFrameCallback')
    }
  })

  it('recovers a decode error on the local preview by remounting it, never by streaming the original', async () => {
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, {
        triage_status: 'kept', diver_id: 1, detection_s: 128,
        trimmed_start_s: 118, effective_start_s: 118,
        preview_url: '/api/v1/clip-triage/candidates/10/preview',
        preview_start_s: 120, preview_end_s: 132,
      })],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const { container } = render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)
    await screen.findByRole('slider')
    const first = container.querySelector('video')!
    expect(first.getAttribute('src')).toBe('blob:/api/v1/clip-triage/candidates/10/preview')
    fireEvent.error(first)
    const video = container.querySelector('video')!
    expect(video).not.toBe(first)
    expect(video.getAttribute('src')).toBe('blob:/api/v1/clip-triage/candidates/10/preview')
    fireEvent.loadedMetadata(video)
    expect(video.currentTime).toBe(6)
  })

  it('keeps mobile diver search beneath the playing clip and supports trim and 1-tap keep', async () => {
    const origMatchMedia = window.matchMedia
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query === '(max-width: 959px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }))
    try {
      vi.spyOn(triageApi, 'getClipTriageSummary').mockResolvedValue({
        ...sampleSummary,
        sessions_has_more: true,
        sessions_next_offset: 1,
      })
      const sessionsSpy = vi.spyOn(triageApi, 'listClipTriageSessions').mockResolvedValue({
        items: [{ session_id: 99, date: '2026-11-10', title: 'Older session', pending: 3, incomplete: 0, extracting: 0, published: 0, rejected: 0 }],
        total: 2,
        has_more: false,
        next_offset: null,
      })
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(
        makeCandidate(10, 120, { diver_id: 1, triage_status: 'kept', extraction_status: 'queued' }),
      )
      const user = userEvent.setup()
      const { container } = render(
        <MemoryRouter initialEntries={['/triage']}>
          <ClipTriage />
        </MemoryRouter>,
      )

      // Full-screen mobile stage mounts with full-bleed video and floating rail
      expect(await screen.findByText(/IMG_2651\.MOV/)).toBeInTheDocument()
      expect(container.querySelector('.triage-mobile-stage')).toBeTruthy()
      expect(container.querySelector('.triage-mobile-stage')).toHaveAttribute('data-panel-open', 'false')
      expect(container.querySelector('.triage-mobile-video')).toBeTruthy()
      const video = container.querySelector('.triage-mobile-video')
      await user.click(screen.getByRole('button', { name: 'Full screen video' }))
      expect(container.querySelector('.triage-mobile-stage')).toHaveAttribute('data-expanded', 'true')
      expect(container.querySelector('.triage-mobile-video')).toBe(video)
      await user.keyboard('{Escape}')
      expect(container.querySelector('.triage-mobile-stage')).toHaveAttribute('data-expanded', 'false')

      // Toggle floating Trim pill on the right rail and nudge start -1s
      const trimBtn = screen.getByRole('button', { name: /Rogner|Trim/i })
      await user.click(trimBtn)
      expect(screen.getByRole('button', { name: /Reculer le début|Move clip start 1 second earlier/i })).toBeInTheDocument()

      await user.click(screen.getByRole('button', { name: '+ Other' }))
      const search = screen.getByRole('combobox', { name: /Search for a diver/i })
      expect(search.closest('.triage-mobile-dock')).toBeTruthy()
      expect(container.querySelector('.triage-mobile-player video')).toBeTruthy()
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      await user.type(search, 'Maxmie')
      expect(screen.getByRole('option', { name: 'Maxime' })).toBeVisible()
      await user.keyboard('{Escape}')
      await user.click(screen.getByRole('button', { name: 'Clip options' }))
      await user.click(screen.getByRole('button', { name: /Load more sessions/i }))
      await waitFor(() => expect(sessionsSpy).toHaveBeenCalled())

      // Enable 1-tap mode and tap diver chip -> keeps immediately in 1 tap!
      await user.click(screen.getByRole('button', { name: /1-tap/i }))
      await user.click(screen.getByRole('button', { name: /Maxime/i }))
      await waitFor(() => {
        expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({ diver_id: 1, triage_status: 'kept' }))
      })
    } finally {
      window.matchMedia = origMatchMedia
    }
  })

  it('loops mobile review ±1s around the detection and shows the whole clip while trimming', async () => {
    const origMatchMedia = window.matchMedia
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query === '(max-width: 959px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }))
    try {
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [makeCandidate(10, 120, { detection_s: 128 })],
        has_more: false,
        next_offset: null,
        divers: sampleDivers,
      })
      const user = userEvent.setup()
      render(
        <MemoryRouter initialEntries={['/triage']}>
          <ClipTriage />
        </MemoryRouter>,
      )
      expect(await screen.findByText(/IMG_2651\.MOV/)).toBeInTheDocument()
      const scrubber = screen.getByRole('slider', { name: /./ })
      expect(scrubber).toHaveAttribute('min', '127')
      expect(scrubber).toHaveAttribute('max', '129')

      await user.click(screen.getByRole('button', { name: /Rogner|Trim/i }))
      expect(scrubber).toHaveAttribute('min', '120')
      expect(scrubber).toHaveAttribute('max', '132')
    } finally {
      window.matchMedia = origMatchMedia
    }
  })

  it.each([false, true])('enters ratings in sequence and edits the first (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', () => ({
      matches: mobile, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    }))
    const candidate = makeCandidate(10, 120, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime',
      dive_code: '020C', platform_type: 'platform', height: '3m',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [candidate], has_more: false, next_offset: null, divers: sampleDivers,
    })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(candidate)
    const user = userEvent.setup()
    const { container } = render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

    const first = await screen.findByRole('button', { name: 'First rating' })
    expect(first).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Second rating' })).toBeDisabled()
    const video = container.querySelector('video')
    const enter = (rating: string) => mobile
      ? user.click(screen.getByRole('button', { name: rating }))
      : user.keyboard(rating.toLowerCase())
    await enter('G')
    expect(screen.getByRole('button', { name: 'Publish dive' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Second rating' })).toHaveAttribute('aria-pressed', 'true')
    await enter('G')
    expect(screen.getByRole('button', { name: 'Second rating G' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'First rating G' }))
    await enter('M')
    expect(screen.getByRole('button', { name: 'First rating M' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Second rating G' })).toBeVisible()
    expect(container.querySelector('video')).toBe(video)
    await user.click(screen.getByRole('button', { name: 'Publish dive' }))
    await waitFor(() => expect(patch).toHaveBeenLastCalledWith(10, expect.objectContaining({
      phase1_performance: 'M', phase2_performance: 'G', confirm_publish: true,
    })))
  })

  it.each([false, true])('loops dive details ±2s on desktop and mobile (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', () => ({
      matches: mobile,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    try {
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [makeCandidate(10, 120, {
          triage_status: 'kept',
          diver_id: 1,
          diver_name: 'Maxime',
          detection_s: 128,
          preview_url: '/api/v1/clip-triage/candidates/10/preview',
          preview_start_s: 120,
          preview_end_s: 132,
        })],
        has_more: false,
        next_offset: null,
        divers: sampleDivers,
      })
      const user = userEvent.setup()
      const { container } = render(
        <MemoryRouter initialEntries={['/triage?tab=incomplete']}>
          <ClipTriage />
        </MemoryRouter>,
      )
      const scrubber = await screen.findByRole('slider')
      expect(scrubber).toHaveAttribute('min', '126')
      expect(scrubber).toHaveAttribute('max', '130')
      const video = container.querySelector('video')!
      fireEvent.loadedMetadata(video)
      expect(video.currentTime).toBe(6)
      video.currentTime = 10
      fireEvent.timeUpdate(video)
      expect(video.currentTime).toBe(6)

      const trim = screen.getByRole('button', { name: 'Trim' })
      await user.click(trim)
      expect(scrubber).toHaveAttribute('min', '120')
      expect(scrubber).toHaveAttribute('max', '132')
      await user.click(trim)
      await user.click(screen.getByRole('button', { name: 'Full screen video' }))
      expect(scrubber).toHaveAttribute('min', '120')
      expect(scrubber).toHaveAttribute('max', '132')
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('plays the local review preview with a source offset', async () => {
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [
        makeCandidate(10, 120, {
          preview_url: '/api/v1/clip-triage/candidates/10/preview?w=120000-132000-v1',
          preview_start_s: 120,
          preview_end_s: 132,
        }),
        makeCandidate(11, 240),
      ],
      has_more: false,
      next_offset: null,
      divers: sampleDivers,
    })
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('x'))
    const { container } = render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )
    await expectActiveClip(120)
    const video = container.querySelector('video') as HTMLVideoElement
    expect(video.getAttribute('src')).toBe('blob:/api/v1/clip-triage/candidates/10/preview?w=120000-132000-v1')

    // Media time 0 is source second 120: metadata load seeks to the clip start in media time.
    Object.defineProperty(video, 'currentTime', { configurable: true, writable: true, value: 0 })
    fireEvent.loadedMetadata(video)
    expect(video.currentTime).toBe(0)
    video.currentTime = 3
    fireEvent.timeUpdate(video)
    expect(await screen.findByText(/02:03/)).toBeInTheDocument()

    // The next clip has no preview yet: nothing to prefetch, and it would play the original.
    expect(fetchSpy).not.toHaveBeenCalled()
  })
  it.each([false, true])('promotes both prepared previews on successive skips (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: mobile,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })))
    const preview = (id: number, start: number) => makeCandidate(id, start, {
      detection_s: start + 5,
      preview_url: `/api/v1/clip-triage/candidates/${id}/preview`,
      preview_start_s: start,
      preview_end_s: start + 12,
    })
    const first = preview(10, 120)
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [first, preview(11, 240), preview(12, 360), preview(13, 480)],
      has_more: false, next_offset: null, divers: sampleDivers,
    })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(first)
    const { container } = render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)

    await expectActiveClip(124)
    expect(container.querySelectorAll('video')).toHaveLength(3)
    const standbys = [...container.querySelectorAll<HTMLVideoElement>('video[aria-hidden="true"]')]
    expect(standbys.map(video => new URL(video.src).pathname)).toEqual([
      '/api/v1/clip-triage/candidates/11/preview',
      '/api/v1/clip-triage/candidates/12/preview',
    ])
    for (const standby of standbys) {
      Object.defineProperty(standby, 'readyState', { configurable: true, value: 3 })
      fireEvent.loadedMetadata(standby)
      expect(standby.currentTime).toBe(4)
    }

    for (const [index, time] of [244, 364].entries()) {
      if (mobile) fireEvent.click(screen.getByRole('button', { name: 'Ignore' }))
      else fireEvent.keyDown(window, { key: 'ArrowRight', code: 'ArrowRight' })
      await expectActiveClip(time)
      expect(container.querySelector('video:not([aria-hidden="true"])')).toBe(standbys[index])
      expect(standbys[index].currentTime).toBe(4)
    }
    expect(patch.mock.calls.map(([id, update]) => [id, update])).toEqual([
      [10, { skip: true }],
      [11, { skip: true }],
    ])
    expect(container.querySelectorAll('video')).toHaveLength(2)
  })

  it('prepares just the next remote preview during local playback and reuses its video on skip', async () => {
    const items = [10, 11, 12].map((id, i) => {
      const start = (i + 1) * 120
      return makeCandidate(id, start, { detection_s: start + 5, preview_url: `/preview/${id}`,
        preview_start_s: start, preview_end_s: start + 12 })
    })
    media.status.set('/preview/11', 'remote')
    media.status.set('/preview/12', 'remote')
    vi.mocked(triageApi.listClipTriageCandidates).mockResolvedValue({
      items, has_more: false, next_offset: null, divers: sampleDivers,
    })
    vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(items[0])
    const { container } = render(<MemoryRouter><ClipTriage /></MemoryRouter>)
    await expectActiveClip(124)
    const standby = container.querySelector('video[aria-hidden="true"]')
    expect(standby).toHaveAttribute('src', '/preview/11')
    expect(container.querySelectorAll('video')).toHaveLength(2)
    fireEvent.keyDown(window, { key: 'ArrowRight', code: 'ArrowRight' })
    await expectActiveClip(244)
    expect(container.querySelector('video:not([aria-hidden="true"])')).toBe(standby)
    expect(container.querySelector('video[aria-hidden="true"]')).toBeNull()
    fireEvent.playing(standby!)
    const next = container.querySelector('video[aria-hidden="true"]')
    expect(next).toHaveAttribute('src', '/preview/12')
    fireEvent.keyDown(window, { key: 'ArrowRight', code: 'ArrowRight' })
    await expectActiveClip(364)
    expect(container.querySelector('video:not([aria-hidden="true"])')).toBe(next)
  })

  it('loops desktop assignment ±1s around the detection and shows the whole clip while trimming', async () => {
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128 })], has_more: false, next_offset: null, divers: sampleDivers,
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)
    expect(clipScrubber()).toHaveAttribute('max', '129')
    expect(screen.queryByRole('button', { name: /Start 1 s earlier|earlier/i })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /Rogner|Trim/i }))
    expect(clipScrubber()).toHaveAttribute('min', '120')
    expect(clipScrubber()).toHaveAttribute('max', '132')
  })

  it('assigns a typed diver name with Enter, so letters never reject or skip', async () => {
    const roster: TriageDiver[] = [
      ...sampleDivers,
      { id: 3, display_name: 'Samuel Xavier', is_own: false, has_account: false, suggested: true },
    ]
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120), makeCandidate(11, 240)], has_more: false, next_offset: null, divers: roster,
    })
    vi.spyOn(triageApi, 'listClipTriageDivers').mockResolvedValue({ items: [], total: 0, has_more: false, next_offset: null })
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
      ...makeCandidate(id, id === 10 ? 120 : 240),
      triage_status: (patch.triage_status ?? 'pending') as ClipCandidate['triage_status'],
      diver_id: patch.diver_id ?? null,
    }))
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(120)

    // "sx": S and X are names now, not skip and reject; initials find Samuel Xavier.
    await user.keyboard('sx')
    expect(screen.getByText('sx')).toHaveClass('triage-typeahead-query')
    expect(screen.getByRole('button', { name: 'Samuel Xavier' })).toHaveAttribute('data-highlighted', 'true')
    expect(patchSpy).not.toHaveBeenCalled()
    await user.keyboard('{Enter}')
    expect(screen.getByRole('button', { name: 'Samuel Xavier' })).toHaveAttribute('aria-pressed', 'true')
    await user.keyboard('{Enter}')
    await expectActiveClip(240)
    expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({ triage_status: 'kept', diver_id: 3 }))

    // Typos are forgiven; a number picks among the matches; the command key rejects.
    await user.keyboard('lo{Escape}')
    expect(screen.queryByText('lo')).not.toBeInTheDocument()
    await user.keyboard('mxa1')
    expect(screen.getByRole('button', { name: 'Maxime' })).toHaveAttribute('aria-pressed', 'true')
    await user.keyboard('{Meta>}{Backspace}{/Meta}')
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(11, expect.objectContaining({ triage_status: 'rejected' })))
  })

  it('fills dive details from the keyboard, one empty step at a time', async () => {
    let candidate = makeCandidate(10, 120, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => ({
      items: [candidate], has_more: false, next_offset: null, divers: sampleDivers,
    }))
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (_, patch) => {
      candidate = { ...candidate, ...patch }
      return candidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

    const code = await screen.findByRole('combobox', { name: 'Dive code' })
    await waitFor(() => expect(code).toHaveFocus())
    await user.keyboard('103b')
    expect(code).not.toHaveFocus()
    await user.keyboard('3')
    expect(screen.getByRole('combobox', { name: 'Apparatus and height' })).toHaveValue('springboard:3m')
    await user.keyboard('5')
    expect(screen.getByRole('combobox', { name: 'Apparatus and height' })).toHaveValue('springboard:3m')
    await user.keyboard('g')
    expect(screen.getByRole('button', { name: 'First rating G' })).toBeVisible()

    // Backspace reopens the last filled step.
    await user.keyboard('{Backspace}m')
    expect(screen.getByRole('button', { name: 'First rating M' })).toBeVisible()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({
      dive_code: '103B', height: '3m', platform_type: 'springboard', performance: 'M', confirm_publish: true,
    })))
  })
  it.each([false, true])('DiverID advances to a likely repeat without assigning it (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', () => ({
      matches: mobile, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    }))
    const divers = [...sampleDivers, { ...sampleDivers[0], id: 3, display_name: 'Inès', is_own: false }]
    const items = [9, 10, 11, 12].map(i => makeCandidate(i, i * 20, { rotation_key: 's', rotation_t: i * 20 }))
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items, has_more: false, next_offset: null, divers,
      rotation: Array.from({ length: 9 }, (_, i) => ({ id: i + 100, key: 's', t: i * 20, diver_ids: [1 + i % 3] })),
    })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue({
      ...items[0], triage_status: 'kept', diver_id: 1,
    })
    vi.spyOn(triageApi, 'getSessionLikeness').mockResolvedValue({
      rule: { score: 0.4, margin: 0.4, nearest: 3, least: 2 }, clips: [], similarity: '',
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    expect(patch).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await expectActiveClip(240)
    expect(patch).toHaveBeenCalledTimes(1)
    expect(patch).toHaveBeenCalledWith(9, expect.objectContaining({ diver_id: 1 }))
  })

  it('DiverID sorts a clip that clearly shows a named diver, and Undo takes it back', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const items = [9, 10, 11, 12].map(i => makeCandidate(i, i * 20, { rotation_key: 's', rotation_t: i * 20 }))
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items, has_more: false, next_offset: null, divers: sampleDivers, rotation: [],
    })
    // Clips 100, 101, 9 and 11 look alike; 10 and 12 look like someone else.
    const ids = [100, 101, 9, 10, 11, 12]
    const group = [0, 0, 0, 1, 0, 1]
    const bytes = new Int8Array(36)
    for (let a = 0; a < 6; a++) for (let b = 0; b < 6; b++) bytes[a * 6 + b] = a === b ? 127 : group[a] === group[b] ? 114 : -38
    const likeness = vi.spyOn(triageApi, 'getSessionLikeness').mockResolvedValue({
      rule: { score: 0.4, margin: 0.4, nearest: 3, least: 2 },
      clips: ids.map((id, index) => ({
        id, t: id * 20, state: index < 2 ? 'named' as const : 'pending' as const, diver_id: index < 2 ? 1 : null, auto: false, doubt: false,
      })),
      similarity: btoa(String.fromCharCode(...new Uint8Array(bytes.buffer))),
    })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => ({
      ...items.find(item => item.id === id)!, ...body,
    } as ClipCandidate))
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalledWith('s', expect.anything()))
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith(11, expect.objectContaining({
      triage_status: 'kept', diver_id: 1, auto_assigned: true,
    })))
    expect(patch).toHaveBeenCalledTimes(2)
    expect(patch.mock.calls[0][0]).toBe(9)
    await expectActiveClip(200)

    await user.click(screen.getByRole('button', { name: /Annuler|Undo/i }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith(11, expect.objectContaining({ triage_status: 'pending', auto_assigned: false })))
    await expectActiveClip(180)
  })

  it('a clip the server refused to sort comes back to the queue', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const items = [9, 10, 11, 12].map(i => makeCandidate(i, i * 20, { rotation_key: 's', rotation_t: i * 20 }))
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items, has_more: false, next_offset: null, divers: sampleDivers, rotation: [],
    })
    // Clips 100, 101, 9 and 11 look alike; 10 and 12 look like someone else.
    const ids = [100, 101, 9, 10, 11, 12]
    const group = [0, 0, 0, 1, 0, 1]
    const bytes = new Int8Array(36)
    for (let a = 0; a < 6; a++) for (let b = 0; b < 6; b++) bytes[a * 6 + b] = a === b ? 127 : group[a] === group[b] ? 114 : -38
    const likeness = vi.spyOn(triageApi, 'getSessionLikeness').mockResolvedValue({
      rule: { score: 0.4, margin: 0.4, nearest: 3, least: 2 },
      clips: ids.map((id, index) => ({
        id, t: id * 20, state: index < 2 ? 'named' as const : 'pending' as const, diver_id: index < 2 ? 1 : null, auto: false, doubt: false,
      })),
      similarity: btoa(String.fromCharCode(...new Uint8Array(bytes.buffer))),
    })
    // Another reviewer took clip 11 back a moment ago: the server leaves it pending.
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => (
      id === 11 ? items.find(item => item.id === 11)! : { ...items.find(item => item.id === id)!, ...body } as ClipCandidate
    ))
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalledWith('s', expect.anything()))
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith(11, expect.objectContaining({
      triage_status: 'kept', diver_id: 1, auto_assigned: true,
    })))
    expect(patch).toHaveBeenCalledTimes(2)
    expect(patch.mock.calls[0][0]).toBe(9)
    await expectActiveClip(200)
    // It is reviewed by hand after the clips that were already waiting.
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await expectActiveClip(240)
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await expectActiveClip(220)
  })

  it('Undo before the answer is saved sends no automatic assignment at all', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const items = [9, 10, 11, 12].map(i => makeCandidate(i, i * 20, { rotation_key: 's', rotation_t: i * 20 }))
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items, has_more: false, next_offset: null, divers: sampleDivers, rotation: [],
    })
    // Clips 100, 101, 9 and 11 look alike; 10 and 12 look like someone else.
    const ids = [100, 101, 9, 10, 11, 12]
    const group = [0, 0, 0, 1, 0, 1]
    const bytes = new Int8Array(36)
    for (let a = 0; a < 6; a++) for (let b = 0; b < 6; b++) bytes[a * 6 + b] = a === b ? 127 : group[a] === group[b] ? 114 : -38
    const likeness = vi.spyOn(triageApi, 'getSessionLikeness').mockResolvedValue({
      rule: { score: 0.4, margin: 0.4, nearest: 3, least: 2 },
      clips: ids.map((id, index) => ({
        id, t: id * 20, state: index < 2 ? 'named' as const : 'pending' as const, diver_id: index < 2 ? 1 : null, auto: false, doubt: false,
      })),
      similarity: btoa(String.fromCharCode(...new Uint8Array(bytes.buffer))),
    })
    let release = () => {}
    const held = new Promise<void>((resolve) => { release = resolve })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => {
      if (id === 9 && body.triage_status === 'kept') await held
      return { ...items.find(item => item.id === id)!, ...body } as ClipCandidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalledWith('s', expect.anything()))
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await expectActiveClip(200)
    await user.click(screen.getByRole('button', { name: /Annuler|Undo/i }))
    await expectActiveClip(180)
    release()
    await waitFor(() => expect(patch.mock.calls.some(([id, body]) => id === 9 && body.triage_status === 'pending')).toBe(true))
    expect(patch.mock.calls.filter(([id]) => id === 11)).toEqual([])
  })

  // Clips of one session that look alike, but for `unlike`; `named` of them already carry Maxime's name.
  const alikeSession = (named: number[], open: number[], unlike: number[] = []) => {
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
    const items = open.map(i => makeCandidate(i, i * 20, { rotation_key: 's', rotation_t: i * 20 }))
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items, has_more: false, next_offset: null, divers: sampleDivers, rotation: [],
    })
    const ids = [...named, ...open]
    const bytes = Int8Array.from({ length: ids.length * ids.length }, (_, cell) => {
      const [a, b] = [ids[Math.floor(cell / ids.length)], ids[cell % ids.length]]
      return a === b ? 127 : unlike.includes(a) === unlike.includes(b) ? 114 : -38
    })
    const likeness = vi.spyOn(triageApi, 'getSessionLikeness').mockResolvedValue({
      rule: { score: 0.4, margin: 0.4, nearest: 3, least: 2 },
      clips: ids.map((id, index) => ({
        id, t: id * 20, state: index < named.length ? 'named' as const : 'pending' as const,
        diver_id: index < named.length ? 1 : null, auto: false, doubt: false,
      })),
      similarity: btoa(String.fromCharCode(...new Uint8Array(bytes.buffer))),
    })
    return { items, likeness }
  }

  it('clips sorted at the end of a session are still sent when the queue moves on to another session', async () => {
    const { items, likeness } = alikeSession([100, 101], [9, 11, 12], [12])
    items[2].rotation_key = 't'
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => ({
      ...items.find(item => item.id === id)!, ...body,
    } as ClipCandidate))
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalledWith('s', expect.anything()))
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await expectActiveClip(240)
    await waitFor(() => expect(patch).toHaveBeenCalledWith(11, expect.objectContaining({ diver_id: 1, auto_assigned: true })))
  })

  it('Undo leaves alone a clip the server had already sorted', async () => {
    const { items, likeness } = alikeSession([100, 101], [9, 11, 12])
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => ({
      ...items.find(item => item.id === id)!, ...body, ...(id === 11 ? { auto_declined: true } : {}),
    } as ClipCandidate))
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalled())
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await waitFor(() => expect(patch.mock.calls.filter(([, body]) => body.auto_assigned === true)).toHaveLength(2))
    await user.click(screen.getByRole('button', { name: /Annuler|Undo/i }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith(12, expect.objectContaining({ triage_status: 'pending', auto_assigned: false })))
    expect(patch.mock.calls.filter(([id, body]) => id === 11 && body.triage_status === 'pending')).toEqual([])
    await expectActiveClip(180)
  })

  it('a clip whose automatic assignment fails for good comes back to the queue', async () => {
    const { items, likeness } = alikeSession([100, 101], [9, 10, 11], [10])
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => {
      if (id === 11) throw Object.assign(new Error('forbidden'), { response: { status: 403 } })
      return { ...items.find(item => item.id === id)!, ...body } as ClipCandidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalled())
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await waitFor(() => expect(patch.mock.calls.some(([id]) => id === 11)).toBe(true))
    await expectActiveClip(200)
    await user.click(screen.getByRole('button', { name: 'Léo' }))
    await expectActiveClip(220)
  })

  it('answers not saved yet sort on screen, and the assignments follow once they are saved', async () => {
    const { items, likeness } = alikeSession([], [9, 10, 11, 12, 13], [13])
    let release = () => {}
    const held = new Promise<void>((resolve) => { release = resolve })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => {
      if (!body.auto_assigned) await held
      return { ...items.find(item => item.id === id)!, ...body } as ClipCandidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalled())
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await expectActiveClip(200)
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    // Sorted on screen at once, as with no connection; sent only once both answers are saved.
    await expectActiveClip(260)
    expect(patch.mock.calls.filter(([, body]) => body.auto_assigned)).toEqual([])
    release()
    await waitFor(() => expect(patch).toHaveBeenCalledWith(12, expect.objectContaining({ diver_id: 1, auto_assigned: true })))
    expect(patch).toHaveBeenCalledWith(11, expect.objectContaining({ diver_id: 1, auto_assigned: true }))
    await expectActiveClip(260)
  })

  it('clips sorted on an answer the server then refuses come back to the queue', async () => {
    const { items, likeness } = alikeSession([], [9, 10, 11, 13], [13])
    let release = () => {}
    const held = new Promise<void>((resolve) => { release = resolve })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, body) => {
      await held
      if (id === 9) throw Object.assign(new Error('forbidden'), { response: { status: 403 } })
      return { ...items.find(item => item.id === id)!, ...body } as ClipCandidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(180)
    await waitFor(() => expect(likeness).toHaveBeenCalled())
    await user.click(screen.getByRole('button', { name: '1-tap' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await user.click(screen.getByRole('button', { name: 'Maxime' }))
    await expectActiveClip(260)
    release()
    // The refused clip returns to the front; clip 11 was never sent and waits at the end.
    await expectActiveClip(180)
    await waitFor(() => expect(patch.mock.calls.some(([id]) => id === 10)).toBe(true))
    expect(patch.mock.calls.filter(([, body]) => body.auto_assigned)).toEqual([])
  })

  it.each([false, true])('suggests whose turn it is and assigns via shortcut (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: mobile,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })))
    const ines: TriageDiver = { id: 3, display_name: 'Inès', is_own: false, has_account: false, suggested: true }
    const turns = [[1, 0], [2, 20], [3, 40], [1, 60], [2, 80]]
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [
        makeCandidate(10, 120, { rotation_key: 's118', rotation_t: 100 }),
        makeCandidate(11, 240, { rotation_key: 's118', rotation_t: 120 }),
      ],
      has_more: false,
      next_offset: null,
      divers: [...sampleDivers, ines],
      rotation: turns.map(([diver, t], index) => ({ id: 500 + index, key: 's118', t, diver_ids: [diver] })),
    })
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
      ...makeCandidate(id, id === 10 ? 120 : 240),
      triage_status: (patch.triage_status ?? 'pending') as ClipCandidate['triage_status'],
      diver_id: patch.diver_id ?? null,
    }))
    const track = vi.spyOn(triageTelemetry, 'track')
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(120)
    expect(track).toHaveBeenCalledWith('clip_shown', expect.objectContaining({
      candidate_id: 10, data: expect.objectContaining({ tab: 'pending', suggested: [3, 1, 2] }),
    }))

    const chips = within(screen.getByRole('group', { name: /Plongeur|Diver/i }))
    expect(chips.getAllByRole('button')[0]).toHaveTextContent('Inès')
    expect(chips.getByRole('button', { name: 'Inès' })).toHaveAttribute('data-highlighted', 'true')
    if (mobile) {
      await user.click(screen.getByRole('button', { name: '1-tap' }))
      await user.click(chips.getByRole('button', { name: 'Inès' }))
    } else await user.keyboard('{Enter}{Enter}')
    await expectActiveClip(240)
    expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({ triage_status: 'kept', diver_id: 3 }))
    expect(track).toHaveBeenCalledWith('decision', expect.objectContaining({
      candidate_id: 10,
      data: expect.objectContaining({ action: 'assign', input: mobile ? 'pointer' : 'key:Enter', diver_id: 3, suggested_rank: 0, chip_rank: 0 }),
    }))

    // The dive just assigned counts at once: Maxime is next.
    expect(chips.getByRole('button', { name: 'Maxime' })).toHaveAttribute('data-highlighted', 'true')
  })

  it.each([false, true])('corrects the diver in Dive details and keeps the draft (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', () => ({
      matches: mobile, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    }))
    const clip = makeCandidate(10, 120, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Sara', dive_code: '103B',
      height: '3m', platform_type: 'springboard', notes: 'Keep this note',
    })
    const next = makeCandidate(11, 240, { triage_status: 'kept', diver_id: 1, diver_name: 'Sara' })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [clip, next],
      has_more: false, next_offset: null,
      divers: [
        { ...sampleDivers[0], display_name: 'Sara' },
        { ...sampleDivers[1], display_name: 'Juliette' },
      ],
    })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate')
      .mockRejectedValueOnce(new Error('Save failed'))
      .mockResolvedValue({ ...clip, diver_id: 2, diver_name: 'Juliette' })
    const user = userEvent.setup()
    const { container } = render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

    await user.click(await screen.findByRole('button', { name: 'Change diver (Sara)' }))
    const video = container.querySelector('video')
    const search = screen.getByRole('combobox', { name: /Search for a diver/i })
    expect(search).toHaveFocus()
    expect(screen.queryByRole('combobox', { name: 'Dive code' })).not.toBeInTheDocument()
    await user.type(search, 'Juli')
    if (mobile) await user.click(screen.getByRole('option', { name: 'Juliette' }))
    else await user.keyboard('{Enter}')

    expect(screen.getByRole('button', { name: 'Change diver (Juliette)' })).toHaveFocus()
    expect(screen.getByRole('combobox', { name: 'Dive code' })).toHaveValue('103B')
    expect(screen.getByRole('combobox', { name: 'Apparatus and height' })).toHaveValue('springboard:3m')
    expect(screen.getByRole('textbox', { name: 'Personal note' })).toHaveValue('Keep this note')
    expect(container.querySelector('video')).toBe(video)
    expect(patch).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: 'Save draft' }))
    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('button', { name: 'Change diver (Juliette)' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Save draft' }))
    await expectActiveClip(240)
    expect(patch).toHaveBeenLastCalledWith(10, expect.objectContaining({
      diver_id: 2, dive_code: '103B', height: '3m', notes: 'Keep this note', confirm_publish: false,
    }))
  })

  it('can correct the synchro partner independently from the primary diver', async () => {
    const clip = makeCandidate(10, 120, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', sync_partner_id: 2, sync_partner_name: 'Léo',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [clip], has_more: false, next_offset: null,
      divers: [...sampleDivers, { ...sampleDivers[1], id: 3, display_name: 'Juliette' }],
    })
    const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue({
      ...clip, sync_partner_id: 3, sync_partner_name: 'Juliette',
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

    await user.click(await screen.findByRole('button', { name: 'Change diver (Maxime + Léo)' }))
    await user.click(screen.getByRole('button', { name: 'Léo' }))
    expect(screen.queryByRole('option', { name: 'Maxime' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('option', { name: 'Juliette' }))
    expect(screen.getByRole('button', { name: 'Change diver (Maxime + Juliette)' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Save draft' }))
    await waitFor(() => expect(patch).toHaveBeenCalledWith(10, expect.objectContaining({ sync_partner_id: 3 })))
    expect(patch.mock.calls[0][1]).not.toHaveProperty('diver_id')
  })

  it.each([false, true])('fills details with the last code and board (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: mobile,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })))
    let candidate = makeCandidate(10, 120, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' })
    const earlier = makeCandidate(9, 60, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', dive_code: '203C', height: '3m', platform_type: 'springboard',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => ({
      items: [candidate, earlier], has_more: false, next_offset: null, divers: sampleDivers,
    }))
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (_, patch) => {
      candidate = { ...candidate, ...patch }
      return candidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

    const code = await screen.findByRole('combobox', { name: 'Dive code' })
    const repeatCode = screen.getByRole('button', { name: '203C' })
    expect(repeatCode).toHaveAttribute('data-highlighted', 'true')
    if (mobile) await user.click(repeatCode)
    else {
      await waitFor(() => expect(code).toHaveFocus())
      await user.keyboard('{Enter}')
    }
    expect(code).toHaveValue('203C')
    expect(code).not.toHaveFocus()
    if (mobile) await user.click(screen.getByRole('button', { name: 'Springboard 3m' }))
    else await user.keyboard('{Enter}')
    expect(screen.getByRole('combobox', { name: 'Apparatus and height' })).toHaveValue('springboard:3m')
    if (mobile) {
      await user.click(screen.getByRole('button', { name: 'B' }))
      await user.click(screen.getByRole('button', { name: 'Publish dive' }))
    } else await user.keyboard('b{Enter}')
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({
      dive_code: '203C', height: '3m', platform_type: 'springboard', performance: 'B', confirm_publish: true,
    })))
  })

  it('shows the whole clip while Shift is held alone', async () => {
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120, { detection_s: 128 })], has_more: false, next_offset: null, divers: sampleDivers,
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(127)

    // A capital letter does not peek.
    await user.keyboard('{Shift>}M{/Shift}')
    expect(clipScrubber()).toHaveAttribute('min', '127')
    await user.keyboard('{Escape}{Shift>}')
    await waitFor(() => expect(clipScrubber()).toHaveAttribute('min', '120'))
    await user.keyboard('{/Shift}')
    expect(clipScrubber()).toHaveAttribute('min', '127')
  })

  it('suggests whose turn it is again after Undo restores a clip from its PATCH response', async () => {
    // A PATCH response replaces queued clips (autosave, undo): it must carry the rotation
    // clock like the list serializer does, or the restored clip loses its turn suggestion.
    const ines: TriageDiver = { id: 3, display_name: 'Inès', is_own: false, has_account: false, suggested: true }
    const turns = [[1, 0], [2, 20], [3, 40], [1, 60], [2, 80]]
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [
        makeCandidate(10, 120, { rotation_key: 's118', rotation_t: 100 }),
        makeCandidate(11, 240, { rotation_key: 's118', rotation_t: 120 }),
      ],
      has_more: false,
      next_offset: null,
      divers: [...sampleDivers, ines],
      rotation: turns.map(([diver, t], index) => ({ id: 500 + index, key: 's118', t, diver_ids: [diver] })),
    })
    vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
      ...makeCandidate(id, id === 10 ? 120 : 240, { rotation_key: 's118', rotation_t: id === 10 ? 100 : 120 }),
      ...patch,
    }))
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(120)
    const chips = within(screen.getByRole('group', { name: /Plongeur|Diver/i }))

    await user.keyboard('{Enter}{Enter}')
    await expectActiveClip(240)
    await user.click(screen.getByRole('button', { name: /Annuler|Undo/i }))
    await expectActiveClip(120)
    expect(chips.getByRole('button', { name: 'Inès' })).toHaveAttribute('data-highlighted', 'true')
  })

  it('keeps server alias matches that the local ranking would drop', async () => {
    const camille = { id: 7, display_name: 'Camille Turner', is_own: false, has_account: false, suggested: false }
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [makeCandidate(10, 120)], has_more: false, next_offset: null, divers: sampleDivers,
    })
    const diversSpy = vi.spyOn(triageApi, 'listClipTriageDivers').mockResolvedValue({
      items: [camille], total: 1, has_more: false, next_offset: null,
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
    await expectActiveClip(120)

    // The roster has no "titi" match; only the server alias search finds Camille.
    await user.keyboard('titi')
    const chips = within(screen.getByRole('group', { name: /Plongeur|Diver/i }))
    await waitFor(() => expect(chips.getByRole('button', { name: 'Camille Turner' })).toBeInTheDocument())
    expect(diversSpy).toHaveBeenCalledWith(expect.objectContaining({ q: 'titi' }), expect.anything())
  })

  it('saves the first rating as single when the second rating is removed', async () => {
    let candidate = makeCandidate(10, 120, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime',
      dive_code: '103B', height: '3m', platform_type: 'springboard',
      phase1_performance: 'G', phase2_performance: 'M', performance: 'M',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => ({
      items: [candidate], has_more: false, next_offset: null, divers: sampleDivers,
    }))
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (_, patch) => {
      candidate = { ...candidate, ...patch }
      return candidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)
    expect(await screen.findByRole('button', { name: 'First rating G' })).toBeVisible()

    await user.keyboard('{Backspace}')
    expect(screen.getByRole('button', { name: 'First rating G' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Second rating' })).toHaveAttribute('aria-pressed', 'true')
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({
      performance: 'G', phase1_performance: null, phase2_performance: null,
    })))

    // Re-entering the phase saves the pair again, superseding the buffered clear.
    await user.keyboard('m')
    await waitFor(() => expect(patchSpy).toHaveBeenLastCalledWith(10, expect.objectContaining({
      phase1_performance: 'G', phase2_performance: 'M',
    })))
    expect(screen.getByRole('button', { name: 'Second rating M' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('saves the pair clear when an erased phase rating is saved explicitly', async () => {
    let candidate = makeCandidate(10, 120, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime',
      dive_code: '103B', height: '3m', platform_type: 'springboard',
      phase1_performance: 'G', phase2_performance: 'M', performance: 'M',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => ({
      items: [candidate], has_more: false, next_offset: null, divers: sampleDivers,
    }))
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (_, patch) => {
      candidate = { ...candidate, ...patch }
      return candidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)
    expect(await screen.findByRole('button', { name: 'First rating G' })).toBeVisible()

    // Erase both phases, let the debounced clear reach the server, then save explicitly:
    // with nothing buffered, only detailChanges can put the clear in the save.
    await user.keyboard('{Backspace}{Backspace}')
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({
      phase1_performance: null, phase2_performance: null,
    })))
    await user.keyboard('{Enter}')
    await waitFor(() => expect(patchSpy).toHaveBeenLastCalledWith(10, expect.objectContaining({
      triage_status: 'kept', phase1_performance: null, phase2_performance: null,
    })))
  })

  it('enters physical digits on the focused code input even when the layout types symbols', async () => {
    let candidate = makeCandidate(10, 120, {
      triage_status: 'kept', diver_id: 1, diver_name: 'Maxime',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => ({
      items: [candidate], has_more: false, next_offset: null, divers: sampleDivers,
    }))
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (_, patch) => {
      candidate = { ...candidate, ...patch }
      return candidate
    })
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

    const code = (await screen.findByRole('combobox', { name: 'Dive code' })) as HTMLInputElement
    await waitFor(() => expect(code).toHaveFocus())
    // AZERTY's unshifted top row: physical Digit1 types '&', Digit0 'à'.
    fireEvent.keyDown(code, { key: '&', code: 'Digit1' })
    await waitFor(() => expect(code).toHaveValue('1'))
    fireEvent.keyDown(code, { key: 'à', code: 'Digit0' })
    await waitFor(() => expect(code).toHaveValue('10'))

    // The digit replaces the selection instead of being appended.
    code.setSelectionRange(1, 2)
    fireEvent.keyDown(code, { key: '&', code: 'Digit1' })
    await waitFor(() => expect(code).toHaveValue('11'))

    // Command shortcuts stay native, and the code still saves through applyCode.
    fireEvent.keyDown(code, { key: '&', code: 'Digit1', metaKey: true })
    expect(code).toHaveValue('11')
    await user.keyboard('3')
    await user.keyboard('b')
    await user.keyboard('{Enter}')
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({ dive_code: '113B' })))
  })

  it.each([false, true])('shows and advances the progress bar on both Assign and Details tabs (mobile: %s)', async (mobile) => {
    vi.stubGlobal('matchMedia', () => ({
      matches: mobile,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    let pendingCount = 2
    let incompleteCount = 2
    vi.spyOn(triageApi, 'getClipTriageSummary').mockImplementation(async () => ({
      can_manage: true,
      pending_count: pendingCount,
      incomplete_count: incompleteCount,
      extracting_count: 0,
      ready_count: 0,
      published_count: 0,
      rejected_count: 0,
      failed_count: 0,
      sessions: [],
      sessions_total: 0,
      sessions_has_more: false,
      sessions_next_offset: null,
    }))
    const pendingItems = [makeCandidate(10, 100), makeCandidate(11, 130)]
    const incompleteItems = [
      makeCandidate(20, 200, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', dive_code: '103B', platform_type: 'springboard', height: '3m', performance: 'G' }),
      makeCandidate(21, 230, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', dive_code: '201B', platform_type: 'springboard', height: '3m', performance: 'G' }),
    ]
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async ({ tab: requestedTab }) => ({
      items: requestedTab === 'incomplete' ? incompleteItems : pendingItems,
      has_more: false,
      next_offset: null,
      divers: sampleDivers,
    }))
    vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => {
      if (id === 10 && patch.triage_status === 'kept') pendingCount = 1
      if (id === 20 && patch.confirm_publish) incompleteCount = 1
      return (id < 20 ? pendingItems : incompleteItems).find((c) => c.id === id)!
    })

    const user = userEvent.setup()
    const { container } = render(
      <MemoryRouter initialEntries={['/triage']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    // Assign tab starts with progress bar visible at 0%
    const assignBar = await screen.findByRole('progressbar')
    expect(assignBar).toHaveAttribute('aria-valuenow', '0')
    await waitFor(() => expect(assignBar).toHaveAttribute('aria-valuetext', '0% · ≈ 20 sec of review'))
    if (mobile) {
      expect(assignBar.closest('.triage-mobile-top')).toBeTruthy()
    }

    // Assigning 1 of 2 advances Assign progress bar to 50%
    await user.click(screen.getByRole('button', { name: /Maxime/i }))
    await user.click(screen.getByRole('button', { name: 'Assign & next' }))
    await waitFor(() => expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '50'))
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuetext', '50% · ≈ 10 sec of review')

    // Switching to Details tab shows an independent progress bar starting at 0%
    await user.click(screen.getByRole('tab', { name: /Dive details/i }))
    await waitFor(() => expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0'))
    if (mobile) {
      expect(container.querySelector('.triage-mobile-top [role="progressbar"]')).toBeTruthy()
    }

    // Publishing 1 of 2 in Details advances Details progress bar to 50%
    await user.click(await screen.findByRole('button', { name: 'Publish dive' }))
    await waitFor(() => expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '50'))
  })

  it('shows the remembered height suggestion on desktop after the first review and supports P+1 / P+3 platform hotkeys', async () => {
    vi.stubGlobal('matchMedia', () => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    const clips = [
      makeCandidate(30, 100, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' }),
      makeCandidate(31, 130, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' }),
    ]
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: clips,
      has_more: false,
      next_offset: null,
      divers: sampleDivers,
    })
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
      ...clips.find((c) => c.id === id)!,
      ...patch,
    }))

    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage?tab=incomplete']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    // Clip 1: type code, then use P + 1 to select Platform 1m, then P + Esc cancel check, then P + 3 for Platform 3m
    const code1 = await screen.findByRole('combobox', { name: 'Dive code' })
    await user.type(code1, '103B')
    // Wait for apparatus step (blur releases focus from code input)
    await waitFor(() => expect(document.activeElement).not.toBe(code1))
    expect(screen.getByText('Platform 1m / 3m')).toBeInTheDocument()

    // P arms platform mode, Esc cancels it
    await user.keyboard('p')
    expect(screen.getAllByText('Choose platform height').length).toBeGreaterThan(0)
    await user.keyboard('{Escape}')
    expect(screen.getByText('Platform 1m / 3m')).toBeInTheDocument()

    // P then 1 selects Platform 1m
    await user.keyboard('p1')
    const select = screen.getByRole('combobox', { name: 'Apparatus and height' }) as HTMLSelectElement
    expect(select.value).toBe('platform:1m')

    // Step back to apparatus and test P then 3 -> Platform 3m
    await user.keyboard('{Backspace}')
    expect(select.value).toBe('')
    await user.keyboard('p3')
    expect(select.value).toBe('platform:3m')

    // Rate and publish clip 1 -> advances to clip 2
    await user.keyboard('g')
    await user.click(screen.getByRole('button', { name: 'Publish dive' }))

    // Clip 2: after entering code on desktop, the remembered "Platform 3m" suggestion button is visible
    const code2 = await screen.findByRole('combobox', { name: 'Dive code' })
    await waitFor(() => expect(code2).toHaveValue(''))
    await user.type(code2, '201B')
    await waitFor(() => expect(document.activeElement).not.toBe(code2))
    const suggestionBtn = await screen.findByRole('button', { name: /Platform 3m/i })
    expect(suggestionBtn).toBeVisible()
    await user.click(suggestionBtn)
    expect((screen.getByRole('combobox', { name: 'Apparatus and height' }) as HTMLSelectElement).value).toBe('platform:3m')
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(31, expect.objectContaining({
      platform_type: 'platform',
      height: '3m',
    })))
  })

  it('toggles DB, HU and SD modifiers cleanly when labeling a dive', async () => {
    vi.stubGlobal('matchMedia', () => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    const clip = makeCandidate(40, 100, {
      triage_status: 'kept',
      diver_id: 1,
      diver_name: 'Maxime',
      dive_code: '103B',
      platform_type: 'springboard',
      height: '3m',
      performance: 'G',
      modifiers: [],
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [clip],
      has_more: false,
      next_offset: null,
      divers: sampleDivers,
    })
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(clip)
    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage?tab=incomplete']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    const dbBtn = await screen.findByRole('button', { name: /DB — Double bounce/i })
    const sdBtn = screen.getByRole('button', { name: /SD — Standing dive/i })
    expect(dbBtn).toHaveAttribute('aria-pressed', 'false')
    await user.click(dbBtn)
    await user.click(sdBtn)
    expect(dbBtn).toHaveAttribute('aria-pressed', 'true')
    expect(sdBtn).toHaveAttribute('aria-pressed', 'true')

    await user.click(screen.getByRole('button', { name: 'Publish dive' }))
    await waitFor(() => expect(patchSpy).toHaveBeenLastCalledWith(40, expect.objectContaining({
      modifiers: ['DB', 'SD'],
      confirm_publish: true,
    })))
  })

  it('labels synchro rating slots by diver and mandates both diver ratings before publishing', async () => {
    vi.stubGlobal('matchMedia', () => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    const synchroClip = makeCandidate(50, 100, {
      triage_status: 'kept',
      diver_id: 1,
      diver_name: 'Maxime',
      sync_partner_id: 2,
      sync_partner_name: 'Léo',
      dive_code: '103B',
      platform_type: 'springboard',
      height: '3m',
    })
    vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
      items: [synchroClip],
      has_more: false,
      next_offset: null,
      divers: sampleDivers,
    })
    const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(synchroClip)
    const user = userEvent.setup()
    render(
      <MemoryRouter initialEntries={['/triage?tab=incomplete']}>
        <ClipTriage />
      </MemoryRouter>,
    )

    const diver1Slot = await screen.findByRole('button', { name: 'Rating for Maxime' })
    const diver2Slot = screen.getByRole('button', { name: 'Rating for Léo' })
    expect(diver1Slot).toHaveAttribute('aria-pressed', 'true')
    expect(diver2Slot).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Save draft' })).toBeInTheDocument()

    // Rating diver 1 alone is NOT enough to publish a synchro dive
    await user.keyboard('g')
    expect(screen.getByRole('button', { name: 'Rating for Maxime G' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Rating for Léo' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Save draft' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Publish dive' })).not.toBeInTheDocument()

    // Backspace takes back diver 1's letter, not the apparatus
    await user.keyboard('{Backspace}')
    expect(screen.getByRole('button', { name: 'Rating for Maxime' })).toHaveAttribute('aria-pressed', 'true')
    await user.keyboard('g')

    // Rating diver 2 unlocks publishing: one letter per diver, never blended
    await user.keyboard('p')
    expect(screen.getByRole('button', { name: 'Rating for Léo P' })).toBeInTheDocument()
    expect(screen.queryByText('/ 10')).not.toBeInTheDocument()
    const publishBtn = screen.getByRole('button', { name: 'Publish dive' })
    await user.click(publishBtn)
    await waitFor(() => expect(patchSpy).toHaveBeenLastCalledWith(50, expect.objectContaining({
      performance: 'G',
      partner_performance: 'P',
      confirm_publish: true,
    })))
    const sent = patchSpy.mock.calls[patchSpy.mock.calls.length - 1]?.[1] ?? {}
    expect(sent).not.toHaveProperty('phase1_performance')
  })

  describe('phone step bar (#269)', () => {
    const phone = () => vi.stubGlobal('matchMedia', vi.fn().mockImplementation(() => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })))
    beforeEach(() => {
      window.localStorage.removeItem('triage.detailsLayout')
      phone()
    })

    it('assigns the likely diver in one tap and skips with the biggest button', async () => {
      const ines: TriageDiver = { id: 3, display_name: 'Inès', is_own: false, has_account: false, suggested: true }
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [
          makeCandidate(10, 120, { rotation_key: 's118', rotation_t: 100 }),
          makeCandidate(11, 240, { rotation_key: 's118', rotation_t: 120 }),
          makeCandidate(12, 360, { rotation_key: 's118', rotation_t: 140 }),
        ],
        has_more: false,
        next_offset: null,
        divers: [...sampleDivers, ines],
        rotation: [[1, 0], [2, 20], [3, 40], [1, 60], [2, 80]].map(([diver, t], index) => ({ id: 500 + index, key: 's118', t, diver_ids: [diver] })),
      })
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
        ...makeCandidate(id, 120),
        triage_status: (patch.triage_status ?? 'pending') as ClipCandidate['triage_status'],
        diver_id: patch.diver_id ?? null,
      }))
      const user = userEvent.setup()
      render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
      await expectActiveClip(120)

      const bar = within(screen.getByRole('group', { name: 'Diver' }))
      const likely = bar.getByRole('button', { name: 'Inès' })
      expect(likely).toHaveAttribute('data-highlighted', 'true')
      expect(likely).toHaveAttribute('data-size', 'lg')
      expect(bar.getByRole('button', { name: 'Ignore' })).toHaveAttribute('data-size', 'xl')
      // The old form and footer give the screen back to the video.
      expect(document.querySelector('.triage-mobile-footer')).toBeNull()

      // Express is on by default: one tap assigns and moves on.
      await user.click(likely)
      await expectActiveClip(240)
      expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({ triage_status: 'kept', diver_id: 3 }))

      await user.click(within(screen.getByRole('group', { name: 'Diver' })).getByRole('button', { name: 'Ignore' }))
      await expectActiveClip(360)
      expect(patchSpy).toHaveBeenCalledWith(11, expect.objectContaining({ skip: true }))
    })

    it('finds any diver by initials without opening the keyboard', async () => {
      const roster: TriageDiver[] = ['Ana', 'Jade', 'Juliette', 'Kris', 'Louis', 'Zoé'].map((display_name, index) => ({
        id: 20 + index, display_name, is_own: false, has_account: false, suggested: false,
      }))
      vi.spyOn(triageApi, 'listClipTriageDivers').mockResolvedValue({ items: roster, total: roster.length, has_more: false, next_offset: null })
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
        ...makeCandidate(id, 120),
        triage_status: (patch.triage_status ?? 'pending') as ClipCandidate['triage_status'],
        diver_id: patch.diver_id ?? null,
      }))
      const user = userEvent.setup()
      render(<MemoryRouter initialEntries={['/triage']}><ClipTriage /></MemoryRouter>)
      await expectActiveClip(120)

      await user.click(screen.getByRole('button', { name: 'Other diver…' }))
      const search = within(screen.getByRole('group', { name: 'Search for a diver…' }))
      await waitFor(() => expect(search.getByRole('button', { name: 'JKL' })).toBeEnabled())
      expect(search.getByRole('button', { name: 'V–Z' })).toBeEnabled()
      expect(search.getByRole('button', { name: 'GHI' })).toBeDisabled()
      expect(screen.queryByRole('textbox')).toBeNull()

      await user.click(search.getByRole('button', { name: 'JKL' }))
      await user.click(search.getByRole('button', { name: 'J' }))
      expect(search.queryByRole('button', { name: 'Kris' })).toBeNull()
      await user.click(search.getByRole('button', { name: 'Juliette' }))

      await expectActiveClip(240)
      expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({ triage_status: 'kept', diver_id: 22 }))
    })

    it('fills the details one step at a time and publishing moves on with Undo', async () => {
      let candidate = makeCandidate(10, 120, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' })
      const next = makeCandidate(11, 240, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' })
      const earlier = makeCandidate(9, 60, {
        triage_status: 'kept', diver_id: 1, diver_name: 'Maxime', dive_code: '203C', height: '3m', platform_type: 'springboard',
      })
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockImplementation(async () => ({
        items: [candidate, next, earlier], has_more: false, next_offset: null, divers: sampleDivers,
      }))
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => {
        if (id === 10) candidate = { ...candidate, ...patch }
        return id === 10 ? candidate : next
      })
      const user = userEvent.setup()
      render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)
      await expectActiveClip(120)

      const bar = () => within(screen.getByRole('group', { name: 'Dive details' }))
      const code = bar().getByRole('button', { name: '203C' })
      expect(code).toHaveAttribute('data-size', 'lg')
      await user.click(code)

      const board = bar().getAllByRole('button').find((button) => button.getAttribute('data-highlighted') === 'true')
      expect(board).toHaveTextContent('3Spr.')
      await user.click(board!)

      const publish = bar().getByRole('button', { name: 'Publish' })
      expect(publish).toBeDisabled()
      await user.click(bar().getByRole('button', { name: 'B' }))
      expect(publish).toBeEnabled()
      // Phase 2 is next, but phase 1 stays one tap away.
      expect(bar().getByRole('button', { name: 'Ph. 2' })).toHaveAttribute('aria-pressed', 'true')
      await user.click(bar().getByRole('button', { name: 'Ph. 1 B' }))
      expect(bar().getByRole('button', { name: 'B' })).toHaveAttribute('aria-pressed', 'true')
      await user.click(bar().getByRole('button', { name: 'G' }))
      expect(bar().getByRole('button', { name: 'Ph. 1 G' })).toBeInTheDocument()
      await user.click(publish)

      await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({
        dive_code: '203C', height: '3m', platform_type: 'springboard', performance: 'G', confirm_publish: true,
      })))
      await expectActiveClip(240)
      expect(screen.getByRole('button', { name: 'Undo' })).toBeInTheDocument()
    })

    it('corrects the diver from the bar, without a form or the keyboard', async () => {
      const clip = makeCandidate(10, 120, {
        triage_status: 'kept', diver_id: 1, diver_name: 'Sara', dive_code: '103B', height: '3m', platform_type: 'springboard',
      })
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [clip], has_more: false, next_offset: null,
        divers: [{ ...sampleDivers[0], display_name: 'Sara' }, { ...sampleDivers[1], display_name: 'Juliette' }],
      })
      vi.spyOn(triageApi, 'listClipTriageDivers').mockResolvedValue({ items: [], total: 0, has_more: false, next_offset: null })
      const patch = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue(clip)
      const user = userEvent.setup()
      render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)

      await user.click(await screen.findByRole('button', { name: 'Change diver (Sara)' }))
      const search = within(screen.getByRole('group', { name: 'Search for a diver…' }))
      expect(screen.queryByRole('combobox')).toBeNull()
      expect(screen.queryByRole('textbox')).toBeNull()
      expect(document.querySelector('.triage-mobile-footer')).toBeNull()
      expect(search.getByRole('button', { name: 'Sara' })).toHaveAttribute('aria-pressed', 'true')
      await user.click(search.getByRole('button', { name: 'Juliette' }))

      expect(screen.getByRole('button', { name: 'Change diver (Juliette)' })).toBeInTheDocument()
      // Back on the details bar, with the code and board kept.
      const bar = within(screen.getByRole('group', { name: 'Dive details' }))
      expect(bar.getByRole('button', { name: '103B' })).toBeInTheDocument()
      expect(patch).not.toHaveBeenCalledWith(10, expect.objectContaining({ dive_code: null }))
    })

    it('keeps rare actions in the menu: modifiers, note, later and reject', async () => {
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [makeCandidate(10, 120, { triage_status: 'kept', diver_id: 1, diver_name: 'Maxime' })],
        has_more: false, next_offset: null, divers: sampleDivers,
      })
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
        ...makeCandidate(id, 120, { triage_status: 'kept', diver_id: 1 }), ...patch,
      }) as ClipCandidate)
      const user = userEvent.setup()
      render(<MemoryRouter initialEntries={['/triage?tab=incomplete']}><ClipTriage /></MemoryRouter>)
      await expectActiveClip(120)

      const bar = within(screen.getByRole('group', { name: 'Dive details' }))
      expect(bar.queryByRole('button', { name: 'Reject' })).toBeNull()
      await user.click(bar.getByRole('button', { name: 'More options' }))
      const menu = within(screen.getByRole('menu'))
      expect(menu.getByRole('menuitem', { name: 'Later' })).toBeInTheDocument()
      expect(menu.getByRole('menuitem', { name: 'Reject' })).toBeInTheDocument()
      await user.click(menu.getByRole('menuitemcheckbox', { name: /^DB/ }))
      await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(10, expect.objectContaining({ modifiers: ['DB'] })))
    })
  })

  describe('self-triage of skipped clips from session card', () => {
    const selfSummary: ClipTriageSummary = {
      can_manage: false,
      self_triage: true,
      pending_count: 2,
      skipped_count: 2,
      incomplete_count: 0,
      extracting_count: 0,
      published_count: 0,
      rejected_count: 0,
      sessions: [
        { session_id: 118, date: '2026-11-25', title: 'Entraînement mer. 18h', pending: 2, skipped: 2, incomplete: 0, extracting: 0, published: 0, rejected: 0, self_triage: true },
      ],
    }
    const ownDiver: TriageDiver[] = [
      { id: 2, display_name: 'Bob', is_own: true, has_account: true, suggested: true },
    ]

    it('lets a diver pass skipped clips locally, undo locally, review again, and claim one as mine', async () => {
      const s1 = makeCandidate(101, 30, { skipped_at: '2026-11-25T18:10:00Z' })
      const s2 = makeCandidate(102, 50, { skipped_at: '2026-11-25T18:10:00Z' })
      const sumSpy = vi.spyOn(triageApi, 'getClipTriageSummary').mockResolvedValue(selfSummary)
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [s1, s2], total: 2, has_more: false, next_offset: null, divers: ownDiver, rotation: [],
      })
      const likenessSpy = vi.spyOn(triageApi, 'getSessionLikeness')
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockImplementation(async (id, patch) => ({
        ...(id === 101 ? s1 : s2), ...patch,
      }) as ClipCandidate)
      const trackSpy = vi.spyOn(triageTelemetry, 'track')

      const user = userEvent.setup()
      render(<MemoryRouter initialEntries={['/triage?session=118']}><ClipTriage /></MemoryRouter>)

      await expectActiveClip(30)
      expect(sumSpy).toHaveBeenCalledWith(expect.anything(), 118)
      expect(likenessSpy).not.toHaveBeenCalled()
      expect(trackSpy).not.toHaveBeenCalled()
      expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull()
      expect(screen.queryByRole('combobox', { name: 'Filter by session' })).toBeNull()

      // Reject shortcuts do nothing in self-triage.
      fireEvent.keyDown(window, { key: 'Backspace', metaKey: true })
      expect(patchSpy).not.toHaveBeenCalled()

      // Trim is hidden on skipped clips before claiming.
      expect(screen.queryByRole('button', { name: 'Trim' })).toBeNull()

      // "Not mine" advances locally without hitting the server, and Undo restores locally.
      await user.click(screen.getByRole('button', { name: 'Not mine' }))
      await expectActiveClip(50)
      expect(patchSpy).not.toHaveBeenCalled()

      await user.click(screen.getByRole('button', { name: 'Undo' }))
      await expectActiveClip(30)
      expect(patchSpy).not.toHaveBeenCalled()

      // Pass both clips -> done state with "Check skipped again" and link back to session.
      await user.click(screen.getByRole('button', { name: 'Not mine' }))
      await expectActiveClip(50)
      await user.click(screen.getByRole('button', { name: 'Not mine' }))
      expect(await screen.findByText('You checked every clip.')).toBeInTheDocument()
      expect(screen.getAllByRole('link', { name: 'Back to session' }).every((el) => el.getAttribute('href') === '/sessions/shared/118')).toBe(true)
      expect(patchSpy).not.toHaveBeenCalled()

      // Review again brings the skipped clips back, and "Mine" claims the clip.
      await user.click(screen.getByRole('button', { name: 'Check again' }))
      await expectActiveClip(30)
      await user.click(screen.getByRole('button', { name: 'Mine' }))
      await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(101, expect.objectContaining({
        diver_id: 2,
        triage_status: 'kept',
        confirm_publish: false,
      })))
      await expectActiveClip(50)
    })

    it('replaces Reject with Not mine in Dive details and hides Export GT in My clips', async () => {
      const ownClip = makeCandidate(201, 70, {
        triage_status: 'kept', diver_id: 2, diver_name: 'Bob', metadata_complete: false,
      })
      vi.spyOn(triageApi, 'getClipTriageSummary').mockResolvedValue({
        ...selfSummary, pending_count: 0, skipped_count: 0, incomplete_count: 1,
      })
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [ownClip], has_more: false, next_offset: null, divers: ownDiver, rotation: [],
      })
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue({
        ...ownClip, triage_status: 'pending', diver_id: null, diver_name: null, skipped_at: '2026-11-25T18:15:00Z',
      })
      const user = userEvent.setup()
      const { unmount } = render(<MemoryRouter initialEntries={['/triage?tab=incomplete&session=118']}><ClipTriage /></MemoryRouter>)

      await expectActiveClip(70)
      expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull()
      await user.click(screen.getByRole('button', { name: 'Not mine' }))
      await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(201, { triage_status: 'pending' }))
      unmount()

      render(<MemoryRouter initialEntries={['/triage?tab=recent&session=118']}><ClipTriage /></MemoryRouter>)
      expect(await screen.findByText('01:10–01:22')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'GT' })).toBeNull()
    })

    it('uses the compact mobile bar without Reject, Modes or Search for a single diver', async () => {
      window.localStorage.setItem('triage.detailsLayout', 'cards')
      const prevMatch = window.matchMedia
      window.matchMedia = ((query: string) => ({
        matches: query.includes('max-width'), media: query, onchange: null,
        addListener: () => {}, removeListener: () => {},
        addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
      })) as typeof window.matchMedia
      onTestFinished(() => { window.matchMedia = prevMatch })

      const s1 = makeCandidate(301, 90, { skipped_at: '2026-11-25T18:10:00Z' })
      vi.spyOn(triageApi, 'getClipTriageSummary').mockResolvedValue(selfSummary)
      vi.spyOn(triageApi, 'listClipTriageCandidates').mockResolvedValue({
        items: [s1], has_more: false, next_offset: null, divers: ownDiver, rotation: [],
      })
      const patchSpy = vi.spyOn(triageApi, 'patchClipCandidate').mockResolvedValue({ ...s1, triage_status: 'kept', diver_id: 2 })
      const user = userEvent.setup()
      render(<MemoryRouter initialEntries={['/triage?session=118']}><ClipTriage /></MemoryRouter>)

      await expectActiveClip(90)
      expect(screen.queryByRole('button', { name: 'More options' })).toBeNull()
      expect(screen.getByRole('button', { name: 'Not mine' })).toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Mine' }))
      await waitFor(() => expect(patchSpy).toHaveBeenCalledWith(301, expect.objectContaining({
        diver_id: 2, triage_status: 'kept',
      })))
    })
  })
})
