// Network traces for the triage lab. A trace is a list of segments
// { ms, kbps, rtt } where kbps = 0 means no connectivity at all (tunnel).
// Traces are seeded so the baseline and a candidate build see the exact
// same link, second by second.

function rng(seed) {
  let s = seed >>> 0
  return () => {
    s = (s + 0x6d2b79f5) >>> 0
    let t = s
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const between = (r, a, b) => a + (b - a) * r()

/**
 * Paris metro on a phone, shaped after the 2026-12-10 sitting: short good
 * windows at stations (the phone pulled up to ~5 Mbit/s), long weak stretches
 * between them, and regular complete dropouts (no bytes for 15-60 s).
 */
function metro(seed, totalMs) {
  const r = rng(seed)
  const out = []
  let t = 0
  while (t < totalMs) {
    const station = { ms: between(r, 25_000, 50_000), kbps: between(r, 3_000, 6_000), rtt: between(r, 60, 120) }
    const tunnel = { ms: between(r, 30_000, 70_000), kbps: between(r, 250, 900), rtt: between(r, 250, 600) }
    out.push(station, tunnel)
    t += station.ms + tunnel.ms
    if (r() < 0.6) {
      const dead = { ms: between(r, 15_000, 60_000), kbps: 0, rtt: 0 }
      out.push(dead)
      t += dead.ms
    }
  }
  return out
}

export const PROFILES = {
  metro,
  weak: (_seed, totalMs) => [{ ms: totalMs, kbps: 1_000, rtt: 300 }],
  good: (_seed, totalMs) => [{ ms: totalMs, kbps: 20_000, rtt: 40 }],
  wifi: (_seed, totalMs) => [{ ms: totalMs, kbps: 60_000, rtt: 15 }],
}

export function buildTrace(profile, seed, totalMs = 60 * 60_000) {
  const make = PROFILES[profile]
  if (!make) throw new Error(`unknown profile ${profile}`)
  const segments = make(seed, totalMs)
  let start = 0
  return segments.map((segment) => {
    const placed = { ...segment, start }
    start += segment.ms
    return placed
  })
}

export function linkAt(trace, elapsedMs) {
  for (const segment of trace) {
    if (elapsedMs < segment.start + segment.ms) return { ...segment, into: elapsedMs - segment.start }
  }
  return { ...trace[trace.length - 1], into: 0 }
}
