import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { NOMINAL_MBPS, canAffordHq, canAffordRate, recordResourceTiming, resetPlaybackPolicy, sampleBuffering, throughputEstimate, watchFrameDrops } from './playbackPolicy'

const timing = (over: Partial<PerformanceResourceTiming>) => ({
  name: '/api/v1/media/cache/42/play',
  transferSize: 1_786_287,
  encodedBodySize: 1_785_987,
  responseStart: 100,
  responseEnd: 1100,
  ...over,
})

beforeEach(() => resetPlaybackPolicy())
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('measures finished same-origin proxy downloads exactly, skipping cache hits and tiny files', () => {
  expect(recordResourceTiming(timing({ transferSize: 0 }))).toBe(false) // HTTP cache
  expect(recordResourceTiming(timing({ encodedBodySize: 50_000 }))).toBe(false) // latency-bound
  expect(recordResourceTiming(timing({ name: 'https://app.example/api/v1/dives/library' }))).toBe(false)
  expect(throughputEstimate()).toBeNull()
  expect(recordResourceTiming(timing({}))).toBe(true)
  expect(throughputEstimate()).toBeCloseTo((1_785_987 * 8) / 1 / 1e6) // ~14.3 Mbps
})

it('the browser downlink hint can unlock Light but never HQ on its own', () => {
  vi.stubGlobal('navigator', { ...navigator, connection: { downlink: 10, effectiveType: '4g' } })
  expect(canAffordRate(2.7)).toBe(true)
  expect(canAffordRate(6.4)).toBe(true) // 10 ≥ 9.6
  expect(canAffordHq()).toBe(false) // Chrome caps downlink at 10 Mbps
  expect(throughputEstimate()).toBeNull()
})

it('samples a background download from buffered media time', () => {
  const video = document.createElement('video')
  const now = vi.spyOn(performance, 'now').mockReturnValue(0)
  const stop = sampleBuffering(video, NOMINAL_MBPS.light)
  Object.defineProperty(video, 'duration', { configurable: true, value: 12 })
  Object.defineProperty(video, 'buffered', { configurable: true, value: { length: 1, end: () => 12, start: () => 0 } })
  now.mockReturnValue(2000) // 12 s of media in 2 s
  video.dispatchEvent(new Event('progress'))
  expect(throughputEstimate()).toBeCloseTo(6 * NOMINAL_MBPS.light)
  stop()
})

it('includes signed same-origin proxy bytes and skips posters and unrelated origins', () => {
  const root = '/media/cache/signed/' + 'a'.repeat(64)
  const name = root + '/proxy_720p/aa/bb/video.mp4?expires=123&sig=test'
  expect(recordResourceTiming(timing({ name: 'https://other.example' + name }))).toBe(false)
  expect(recordResourceTiming(timing({ name: root + '/poster/aa/bb/img.jpg' }))).toBe(false)
  expect(recordResourceTiming(timing({ name }))).toBe(true)
  expect(throughputEstimate()).toBeCloseTo(14.288)
})

it('counts only newly buffered seconds across seeks and preloaded ranges', () => {
  const video = document.createElement('video')
  const now = vi.spyOn(performance, 'now').mockReturnValue(0)
  Object.defineProperty(video, 'duration', { value: 30 })
  const buffered = { length: 1, start: (i: number) => i ? 25 : 0, end: (i: number) => i ? 30 : 3 }
  Object.defineProperty(video, 'buffered', { value: buffered })
  const stop = sampleBuffering(video, 2)
  buffered.length = 2
  now.mockReturnValue(5000)
  video.dispatchEvent(new Event('progress'))
  expect(throughputEstimate()).toBe(2)
  stop()
})

it('responds to sustained dropped frames, excluding seeks and isolated bursts', () => {
  const video = document.createElement('video')
  Object.defineProperty(video, 'paused', { value: false })
  let frames = 0
  Object.defineProperty(video, 'getVideoPlaybackQuality', { value: () => ({
    totalVideoFrames: frames, droppedVideoFrames: frames / 5,
  }) })
  const overload = vi.fn()
  const stop = watchFrameDrops(video, overload)
  const advance = () => { frames += 30; video.dispatchEvent(new Event('timeupdate')) }
  advance()
  video.dispatchEvent(new Event('seeking'))
  advance()
  expect(overload).not.toHaveBeenCalled()
  advance()
  expect(overload).toHaveBeenCalledTimes(1)
  stop?.()
  advance()
  expect(overload).toHaveBeenCalledTimes(1)
})

it('on a weak link, the adaptive stream starts on Lite only for clips that have it', async () => {
  const { autoHlsUrl, recordThroughput } = await import('./playbackPolicy')
  const { resetHlsPlayback } = await import('./hlsPlayback')
  resetHlsPlayback({ apple: true, mse: true })
  recordThroughput(8)
  expect(autoHlsUrl('a', 'apple', true)).toBe('/api/v1/media/a/hls.m3u8')
  resetPlaybackPolicy()
  recordThroughput(1)
  expect(autoHlsUrl('a', 'apple', true)).toBe('/api/v1/media/a/hls.m3u8?start=lite')
  expect(autoHlsUrl('a', 'apple', false)).toBeNull()
})
