/**
 * Évaluations space (issue #68): one row of three tabs. "Judge" has no lobby:
 * when the server overview says today's dives are waiting, the stage opens
 * straight away; closing it lands on the judges' table (today's carnets,
 * judging style, next hand). A paused session is not re-launched until the
 * member leaves the page. A started session is mounted/unmounted so leaving
 * it clears its draft and evaluation-scope media references.
 */
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { loadChunk, loadChunkPrefetch } from '../utils/chunkLoad'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useEvaluationDrawSize } from '../hooks/useEvaluationDrawSize'
import { useAuth } from '../contexts/AuthContext'
import { OwnedRequests, MyJudgements } from '../components/evaluation/EvaluationSpaces'
import '../components/code-analysis/codeAnalysis.css'
import '../components/evaluation/evaluationA.css'
import '../components/evaluation/evaluationHub.css'
import AutomaticScores from '../components/evaluation/AutomaticScores'
import JudgeTable from '../components/evaluation/JudgeTable'
import WarmUp from '../components/evaluation/EvaluationWarmUp'
import { getEvaluationOverview, type EvaluationOverview } from '../services/evaluationApi'
import { MobileShellActions } from '../navigation/mobileShellActions'

const loadJurySession = () => import('../components/evaluation/JurySession')
const JurySession = lazy(() => loadChunk(loadJurySession))
// Mount warm-up is speculative: a chunk failure here must not reload the
// healthy Evaluations page (the guarded reload is reserved for real route
// loads, above); the prefetch takes the raw import, not the guarded loader.
const warmJurySession = () =>
  loadChunkPrefetch(loadJurySession).catch(() => {})

type Tab = 'judge' | 'dives' | 'history'
const TABS: Array<{ key: Tab; label: string }> = [
  { key: 'judge', label: 'evaluations.judgeSection' },
  { key: 'dives', label: 'evaluations.tabMyDives' },
  { key: 'history', label: 'evaluations.tabHistory' },
]
/* Links and saved tab contexts from the previous two-level layout. */
const LEGACY: Record<string, Tab> = { automatic: 'judge', jury: 'judge', community: 'dives', mine: 'dives', judgements: 'history' }

type Active =
  | { kind: 'daily'; resumeStackId?: number; doneBefore: number }
  | { kind: 'extra' }
  | { kind: 'requests' }

export default function Evaluations() {
  const { t } = useTranslation()
  const { user } = useAuth()
  const [search, setSearch] = useSearchParams()
  const requested = search.get('tab') ?? ''
  // Consultation first: the page opens on MY DIVES; the judge stage is an
  // explicit tab (never the arrival view).
  const tab: Tab = TABS.some(item => item.key === requested) ? requested as Tab : LEGACY[requested] ?? 'dives'
  const setTab = (value: Tab) => setSearch(previous => { const next = new URLSearchParams(previous); next.set('tab', value); return next })
  const rawHistoryPage = search.get('historyPage') ?? '1'
  const historyPage = /^\d{1,6}$/.test(rawHistoryPage) && Number(rawHistoryPage) >= 1 ? Number(rawHistoryPage) : 1
  const setHistoryPage = (page:number) => setSearch(previous => { const next = new URLSearchParams(previous); if (page <= 1) next.delete('historyPage'); else next.set('historyPage', String(page)); return next })
  const [judging, setJudging] = useState(false)
  // Survives tab switches inside the page, resets when the member leaves it.
  const [paused, setPaused] = useState(false)

  useEffect(() => {
    document.title = `${t('evaluations.title')} · Dive Analyser`
    return () => {
      document.title = 'Dive Analyser'
    }
  }, [t])

  return (
    <div className="evaluations-page" data-judging={judging ? 'true' : undefined}>
      <div className="evaluations-heading">
        <h1 className="evaluations-title">{t('evaluations.title')}</h1>
        <Link className="eval-room-link" to="/room" aria-label={t("room.title")}>
          <span className="eval-room-full">{t("room.title")}</span>
          <span className="eval-room-short" aria-hidden>{t("evaluations.roomShort")}</span>
        </Link>
        <MobileShellActions />
      </div>
      <div className="evaluations-navigation"><Tabs tab={tab} onTab={setTab} /></div>
      <div key={tab} className="evaluations-body" role="tabpanel" id="evaluations-panel" aria-labelledby={`evaluations-tab-${tab}`}>
        {tab === 'judge' && <JudgeHub key={user?.user_id ?? 'guest'} paused={paused} onPause={() => setPaused(true)} onStageChange={setJudging} onHistory={() => setTab('history')} />}
        {tab === 'dives' && (
          <div className="eval-mine-layout">
            <section className="eval-section">
              <h2>{t('evaluations.tabMine')}</h2>
              <OwnedRequests />
            </section>
            <AutomaticScores />
          </div>
        )}
        {tab === 'history' && <MyJudgements page={historyPage} onPage={setHistoryPage} />}
      </div>
      {!user && <p className="eval-error" role="alert">{t('evaluations.signInNeeded')}</p>}
    </div>
  )
}

/** Underline tabs with an indicator that glides to the selected tab. */
function Tabs({ tab, onTab }: { tab: Tab; onTab: (tab: Tab) => void }) {
  const { t } = useTranslation()
  const listRef = useRef<HTMLDivElement>(null)
  const [indicator, setIndicator] = useState<{ left: number; width: number } | null>(null)
  useLayoutEffect(() => {
    const place = () => {
      const button = listRef.current?.querySelector<HTMLButtonElement>('[aria-selected="true"]')
      if (button) setIndicator({ left: button.offsetLeft, width: button.offsetWidth })
    }
    place()
    // Labels and fonts can settle after the first paint: follow the row's size.
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(place)
    if (listRef.current) observer?.observe(listRef.current)
    window.addEventListener('resize', place)
    return () => { observer?.disconnect(); window.removeEventListener('resize', place) }
  }, [tab, t])
  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const idx = TABS.findIndex(item => item.key === tab)
    if (idx < 0) return
    let nextIdx = -1
    if (event.key === 'ArrowRight') nextIdx = (idx + 1) % TABS.length
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + TABS.length) % TABS.length
    else if (event.key === 'Home') nextIdx = 0
    else if (event.key === 'End') nextIdx = TABS.length - 1
    if (nextIdx < 0) return
    event.preventDefault()
    const nextKey = TABS[nextIdx].key
    onTab(nextKey)
    listRef.current?.querySelector<HTMLButtonElement>(`#evaluations-tab-${nextKey}`)?.focus()
  }
  return (
    <div className="evaluations-tabs" role="tablist" aria-label={t('evaluations.tabsAria')} ref={listRef} onKeyDown={onKeyDown}>
      {TABS.map(({ key, label }) => (
        <button
          key={key}
          type="button"
          role="tab"
          id={`evaluations-tab-${key}`}
          tabIndex={tab === key ? 0 : -1}
          aria-selected={tab === key}
          aria-controls="evaluations-panel"
          onClick={() => onTab(key)}
        >
          {t(label)}
        </button>
      ))}
      {indicator && <span className="evaluations-tab-indicator" aria-hidden style={{ transform: `translateX(${indicator.left}px)`, width: indicator.width }} />}
    </div>
  )
}

function JudgeHub({ paused, onPause, onStageChange, onHistory }: {
  paused: boolean
  onPause: () => void
  onStageChange: (judging: boolean) => void
  onHistory: () => void
}) {
  const { t } = useTranslation()
  const { user } = useAuth()
  const [drawSize, setDrawSize] = useEvaluationDrawSize(user?.user_id)
  const [overview, setOverview] = useState<EvaluationOverview | null>(null)
  const [failed, setFailed] = useState(false)
  const [active, setActive] = useState<Active | null>(null)

  const refresh = useCallback(() => {
    setFailed(false)
    getEvaluationOverview().then(setOverview).catch(() => setFailed(true))
  }, [])
  useEffect(refresh, [refresh])
  useEffect(() => { void warmJurySession() }, [])

  const resume = overview?.today.resume ?? null
  const daily = useCallback((): Active => resume
    ? { kind: 'daily', resumeStackId: resume.stack_id, doneBefore: resume.total - resume.remaining }
    : { kind: 'daily', doneBefore: 0 }, [resume])

  // No lobby: dives waiting today means the stage opens right away.
  const waiting = !!overview && (!!resume || !overview.today.daily)
  useEffect(() => {
    if (waiting && !paused && !active) setActive(daily())
  }, [waiting, paused, active, daily])

  const leave = useCallback(() => {
    onPause()
    setActive(null)
    onStageChange(false)
    setOverview(null)
    refresh()
  }, [onPause, onStageChange, refresh])

  if (active) {
    return (
      <Suspense fallback={<WarmUp />}>
        {active.kind === 'requests'
          ? <JurySession key="requests" autoStart onStageChange={onStageChange} onDone={leave} />
          : <JurySession
              key={active.kind}
              automatic
              drawSize={drawSize}
              autoStart
              daily={active.kind === 'daily'}
              resumeStackId={active.kind === 'daily' ? active.resumeStackId : undefined}
              doneBefore={active.kind === 'daily' ? active.doneBefore : 0}
              onStageChange={onStageChange}
              onDone={leave}
            />}
      </Suspense>
    )
  }
  if (failed) {
    return (
      <div className="eval-state" role="alert">
        <p>{t('evaluations.loadError')}</p>
        <button type="button" className="eval-start" onClick={refresh}>{t('evaluations.retry')}</button>
      </div>
    )
  }
  if (!overview || (waiting && !paused)) return <WarmUp />
  return (
    <JudgeTable
      overview={overview}
      drawSize={drawSize}
      onDrawSizeChange={setDrawSize}
      onResume={() => setActive(daily())}
      onDeal={() => setActive({ kind: 'extra' })}
      onRequests={() => setActive({ kind: 'requests' })}
      onHistory={onHistory}
    />
  )
}
