// Memory only. Authentication changes and writes invalidate these alongside
// one-shot navigation intent. Old promises cannot repopulate a cleared map.
type Entry = { value?: unknown; savedAt?: number; pending?: Promise<unknown>; speculative?: boolean }
const entries = new Map<string, Entry>()
const FRESH = 15_000
const RETAIN = 60_000
const LIMIT = 32

export function clearRouteReads(prefix?: string) {
  if (!prefix) entries.clear()
  else for (const key of entries.keys()) if (key.startsWith(prefix)) entries.delete(key)
}

export function routeRead<T>(key: string, fetchData: () => Promise<T>) {
  function peek(): T | undefined {
    const entry = entries.get(key)
    if (entry?.savedAt == null) return
    const age = Date.now() - entry.savedAt
    if (age >= 0 && age < RETAIN) return entry.value as T
  }

  function load(speculative = false): Promise<T> {
    const entry = entries.get(key) ?? {}
    const cached = peek()
    if (cached !== undefined && Date.now() - entry.savedAt! < FRESH) return Promise.resolve(cached)
    if (entry.pending) {
      const pending = entry.pending as Promise<T>
      if (!speculative && entry.speculative) {
        return pending.catch(error => {
          if (entries.get(key) !== entry) throw error
          return load()
        })
      }
      return pending
    }
    if (!entries.has(key) && entries.size >= LIMIT) entries.delete(entries.keys().next().value!)
    entries.set(key, entry)
    entry.speculative = speculative
    entry.pending = fetchData().then(value => {
      entry.value = value
      entry.savedAt = Date.now()
      return value
    }).catch(error => {
      if (entries.get(key) === entry && !speculative) entries.delete(key)
      throw error
    }).finally(() => { entry.pending = undefined })
    return entry.pending as Promise<T>
  }

  return {
    key, peek,
    savedAt: () => entries.get(key)?.savedAt,
    invalidate: () => entries.delete(key),
    load: () => load(),
    warm: () => { void load(true).catch(() => {}) },
  }
}
