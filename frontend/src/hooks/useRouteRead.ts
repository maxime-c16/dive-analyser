import { useEffect, useState } from 'react'
import type { routeRead } from '../services/routeRead'

// The key includes every parameter. Never render the previous scope while
// waiting for a newly selected one, even for the first render after a switch.
export function useRouteRead<T>(read: ReturnType<typeof routeRead<T>>, revision = 0, enabled = true) {
  const snapshot = () => ({ key: read.key, data: read.peek(), savedAt: read.savedAt(), failed: false })
  const [result, setResult] = useState(snapshot)
  if (result.key !== read.key) setResult(snapshot())
  useEffect(() => {
    if (!enabled) return
    let current = true
    read.load().then(
      data => {
        if (!current) return
        const savedAt = read.savedAt()
        setResult(previous => previous.data === data && previous.savedAt === savedAt && !previous.failed
          ? previous : { key: read.key, data, savedAt, failed: false })
      },
      () => { if (current) setResult({ key: read.key, data: undefined, savedAt: undefined, failed: true }) },
    )
    return () => { current = false }
  }, [read.key, revision, enabled])
  return { ...result, loading: result.data === undefined && !result.failed }
}
