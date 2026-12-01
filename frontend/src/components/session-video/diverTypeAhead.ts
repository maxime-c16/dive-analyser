export function searchText(value: string): string {
  return value.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().trim().replace(/\s+/g, ' ')
}

/** Letters a type-ahead query can hold (accents fold away in matching). */
export function isNameKey(key: string): boolean {
  return key.length === 1 && /\p{L}/u.test(key)
}

/** Can `query` be cut into prefixes of successive words, in order? ("mc" → Maxime Cauchy, "maxc" too). */
function wordPrefixChain(query: string, words: string[], from = 0): boolean {
  if (!query) return true
  for (let w = from; w < words.length; w++) {
    const word = words[w]
    for (let n = Math.min(word.length, query.length); n >= 1; n--) {
      if (word.startsWith(query.slice(0, n)) && wordPrefixChain(query.slice(n), words, w + 1)) return true
    }
  }
  return false
}

/** Optimal string alignment distance, capped: enough to forgive one slip or swapped pair. */
function editDistance(a: string, b: string): number {
  const d: number[][] = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array(b.length).fill(0)])
  for (let j = 1; j <= b.length; j++) d[0][j] = j
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1)
    }
  }
  return d[a.length][b.length]
}

/** Letters in order from the start of a word ("mxe" → Maxime); stray letters elsewhere are noise. */
function subsequenceGaps(query: string, words: string[]): number | null {
  let best: number | null = null
  words.forEach((word, w) => {
    if (word[0] !== query[0]) return
    const rest = words.slice(w).join('')
    let gaps = 0
    let at = 0
    for (const char of query.slice(1)) {
      const next = rest.indexOf(char, at + 1)
      if (next < 0) return
      gaps += next - at - 1
      at = next
    }
    if (best == null || gaps < best) best = gaps
  })
  return best
}

function score(query: string, name: string): number {
  const full = searchText(name)
  const words = full.split(' ')
  if (full.startsWith(query)) return 1000
  if (words.some((word) => word.startsWith(query))) return 900
  if (wordPrefixChain(query, words)) return 800
  const gaps = subsequenceGaps(query, words)
  if (gaps != null) return 600 - Math.min(gaps, 100)
  if (query.length >= 3) {
    // People rarely miss the first letter; allowing it would match almost anything.
    // A swapped or wrong letter beats a missing or extra one.
    const typo = (delta: number) => words.some((word) => {
      const length = query.length + delta
      return word[0] === query[0] && length <= word.length && editDistance(query, word.slice(0, length)) <= 1
    })
    if (typo(0)) return 320
    if (typo(-1) || typo(1)) return 300
  }
  return 0
}

/**
 * Ranks divers for keyboard assignment: name prefix, word prefix, initials,
 * in-order letters, then one typo. Ties keep roster order (recent first).
 */
export function rankDivers<T extends { display_name: string }>(query: string, roster: T[], limit = 6): T[] {
  const normalized = searchText(query).replace(/ /g, '')
  if (!normalized) return []
  return roster
    .map((diver, index) => ({ diver, index, score: score(normalized, diver.display_name) }))
    .filter((entry) => entry.score > 0)
    .sort((a, b) => b.score - a.score || a.index - b.index)
    .slice(0, limit)
    .map((entry) => entry.diver)
}
