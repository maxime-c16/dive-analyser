import { useEffect, useState } from 'react'
import { ScanFace } from 'lucide-react'
import { getDiverIdStats, type DiverIdStats as Stats } from '../../services/clipTriageApi'

/** One line for admins: how DiverID's automatic assignments held up under review. */
export default function DiverIdStats() {
  const [stats, setStats] = useState<Stats | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    getDiverIdStats(controller.signal).then(setStats).catch(() => undefined)
    return () => controller.abort()
  }, [])
  if (!stats) return null
  const reviewed = stats.confirmed + stats.changed
  return (
    <p aria-label="DiverID" className="flex flex-wrap items-center gap-x-2 gap-y-1 border border-app bg-app-panel px-4 py-3 text-sm text-app-muted">
      <ScanFace className="h-4 w-4 text-app-accent" aria-hidden />
      <b className="text-app-text">DiverID</b>
      {stats.assigned === 0 ? <span>No automatic assignment yet</span> : <>
        <span><b className="text-app-text">{stats.assigned.toLocaleString()}</b> assigned automatically</span>
        <span>· <b className="text-app-text">{reviewed.toLocaleString()}</b> reviewed</span>
        {reviewed > 0 && <span>· <b className="text-app-text">{stats.changed.toLocaleString()}</b> corrected</span>}
        {stats.precision != null && <span>· <b className="text-app-text">{(stats.precision * 100).toFixed(1)}%</b> right</span>}
        {stats.rejected > 0 && <span>· {stats.rejected.toLocaleString()} not a dive</span>}
        {stats.undone > 0 && <span>· {stats.undone.toLocaleString()} undone</span>}
      </>}
    </p>
  )
}
