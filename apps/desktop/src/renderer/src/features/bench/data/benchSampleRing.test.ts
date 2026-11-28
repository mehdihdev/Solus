// SOLUSDEV-330 P2-10: the client ring (live-bench.md Appendix B, "One realtime source and the client ring").
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import {
  RING_MAX_AGE_MS,
  RING_MAX_POINTS,
  RING_MAX_SERIES,
  RING_STALE_MS,
  benchSampleRing,
  useBenchRingVersion,
  useBenchSeries
} from './benchSampleRing'

const SCOPE = 'scope-a'
const T0 = Date.parse('2026-11-18T10:00:00.000Z')
const at = (ms: number): string => new Date(ms).toISOString()

/** One device with one signal; `samples` are `[t ms, value]`. */
const device = (
  id: string,
  signal: string,
  samples: readonly (readonly [number, number])[]
): BenchDeviceRecent => ({
  device_id: id,
  resolved_entity_id: null,
  signals: [{ signal, points: samples.map(([t, v]) => ({ timestamp: at(t), value: v })) }]
})

const times = (deviceId: string, signal: string): number[] =>
  (benchSampleRing.series(deviceId, signal)?.points ?? []).map((p) => p.t)
const version = (): number => useBenchRingVersion.getState().version

beforeEach(() => {
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  benchSampleRing.reset()
})
afterEach(() => vi.useRealTimers())

describe('benchSampleRing.ingest', () => {
  it('states the bounds of the wireflow', () => {
    expect([RING_MAX_POINTS, RING_MAX_AGE_MS, RING_MAX_SERIES, RING_STALE_MS]).toEqual([
      2048, 120_000, 1024, 3000
    ])
  })

  it('appends newer points to a series keyed by device and signal', () => {
    benchSampleRing.ingest(SCOPE, [device('arm/elbow', 'elbow.position', [[T0, 1]])], 50)
    benchSampleRing.ingest(SCOPE, [device('arm/elbow', 'elbow.position', [[T0 + 20, 2]])], 70)

    expect(benchSampleRing.series('arm/elbow', 'elbow.position')).toEqual({
      points: [
        { t: T0, v: 1 },
        { t: T0 + 20, v: 2 }
      ],
      lastArrival: 70,
      unit: null
    })
    expect(benchSampleRing.series('arm/elbow', 'elbow.current')).toBeNull()
    expect(benchSampleRing.series('arm/wrist', 'elbow.position')).toBeNull()
  })

  it('drops a point with the same or an older time, also inside one frame', () => {
    benchSampleRing.ingest(
      SCOPE,
      [
        device('d', 's', [
          [T0, 1],
          [T0 + 10, 2]
        ])
      ],
      1
    )
    benchSampleRing.ingest(
      SCOPE,
      [
        device('d', 's', [
          [T0 + 10, 9],
          [T0 - 5, 9],
          [T0 + 30, 3],
          [T0 + 20, 9]
        ])
      ],
      2
    )

    expect(benchSampleRing.series('d', 's')?.points).toEqual([
      { t: T0, v: 1 },
      { t: T0 + 10, v: 2 },
      { t: T0 + 30, v: 3 }
    ])
  })

  it('moves lastArrival only when a point was appended', () => {
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], 100)
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], 200)
    expect(benchSampleRing.series('d', 's')?.lastArrival).toBe(100)

    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0 + 1, 1]])], 300)
    expect(benchSampleRing.series('d', 's')?.lastArrival).toBe(300)
  })

  it('makes no series from a frame that carries no usable point', () => {
    const empty: BenchDeviceRecent = {
      device_id: 'd',
      resolved_entity_id: null,
      signals: [
        { signal: 'none', points: [] },
        { signal: 'undated', points: [{ timestamp: 'not a date', value: 1 }] },
        { signal: 'nan', points: [{ timestamp: at(T0), value: Number.NaN }] }
      ]
    }
    benchSampleRing.ingest(SCOPE, [empty], 1)

    expect(benchSampleRing.series('d', 'none')).toBeNull()
    expect(benchSampleRing.series('d', 'undated')).toBeNull()
    expect(benchSampleRing.series('d', 'nan')).toBeNull()
  })
})

describe('the bounds of the ring', () => {
  it('keeps at most 2048 points of a series, the newest', () => {
    const many = Array.from({ length: 128 }, (_, i) => i)
    for (let frame = 0; frame < 20; frame += 1) {
      const samples = many.map((i) => [T0 + frame * 128 + i, i] as const)
      benchSampleRing.ingest(SCOPE, [device('d', 's', samples)], frame)
    }

    const kept = times('d', 's')
    expect(kept).toHaveLength(RING_MAX_POINTS)
    expect(kept[kept.length - 1]).toBe(T0 + 20 * 128 - 1)
    expect(kept[0]).toBe(T0 + 20 * 128 - RING_MAX_POINTS)
  })

  it('keeps nothing older than 120 s behind the newest point', () => {
    benchSampleRing.ingest(
      SCOPE,
      [
        device('d', 's', [
          [T0, 1],
          [T0 + 1000, 2]
        ])
      ],
      1
    )
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0 + RING_MAX_AGE_MS + 500, 3]])], 2)

    expect(times('d', 's')).toEqual([T0 + 1000, T0 + RING_MAX_AGE_MS + 500])
  })

  it('keeps samples dated 1970: nothing is filtered by the wall clock', () => {
    benchSampleRing.ingest(
      SCOPE,
      [
        device('board', 'a0', [
          [0, 1],
          [20, 2]
        ])
      ],
      T0
    )

    expect(times('board', 'a0')).toEqual([0, 20])
    expect(benchSampleRing.series('board', 'a0')?.lastArrival).toBe(T0)
  })

  it('drops the least recently fed series past 1024', () => {
    const frame = (from: number, count: number, t: number): BenchDeviceRecent[] =>
      Array.from({ length: count }, (_, i) => device(`d${from + i}`, 's', [[t, 1]]))
    benchSampleRing.ingest(SCOPE, frame(0, RING_MAX_SERIES, T0), 1)
    // d0 is fed again, so d1 is now the least recently fed.
    benchSampleRing.ingest(SCOPE, [device('d0', 's', [[T0 + 1, 2]])], 2)
    benchSampleRing.ingest(SCOPE, frame(RING_MAX_SERIES, 1, T0), 3)

    expect(benchSampleRing.series('d0', 's')?.points).toHaveLength(2)
    expect(benchSampleRing.series('d1', 's')).toBeNull()
    expect(benchSampleRing.series('d2', 's')).not.toBeNull()
    expect(benchSampleRing.series(`d${RING_MAX_SERIES}`, 's')).not.toBeNull()
  })
})

describe('the scope of the ring', () => {
  it('clears everything when the scope differs from the last one', () => {
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], 1)
    benchSampleRing.ingest('scope-b', [device('other', 's', [[T0, 1]])], 2)

    expect(benchSampleRing.series('d', 's')).toBeNull()
    expect(benchSampleRing.series('other', 's')).not.toBeNull()

    benchSampleRing.ingest(SCOPE, [], 3)
    expect(benchSampleRing.series('other', 's')).toBeNull()
  })

  it('holds nothing after reset', () => {
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], 1)
    benchSampleRing.reset()

    expect(benchSampleRing.series('d', 's')).toBeNull()
  })

  it('empties itself when the account changes, and not on a token refresh', () => {
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], 1)
    useAuthStore.setState({ accessToken: 'fixture-b' })
    expect(benchSampleRing.series('d', 's')).not.toBeNull()

    useAuthStore.setState({ user: { email: 'ben@example.test' } })
    expect(benchSampleRing.series('d', 's')).toBeNull()

    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], 2)
    useAuthStore.setState({ status: 'unauthenticated', user: null })
    expect(benchSampleRing.series('d', 's')).toBeNull()
  })
})

describe('the ring version counter', () => {
  it('moves at most four times a second however many frames arrive', () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    benchSampleRing.reset()
    const before = version()

    for (let ms = 0; ms < 1000; ms += 10) {
      benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0 + ms, ms]])], T0 + ms)
      vi.advanceTimersByTime(10)
    }

    const moved = version() - before
    expect(moved).toBeGreaterThanOrEqual(3)
    expect(moved).toBeLessThanOrEqual(4)
    expect(times('d', 's')).toHaveLength(100)
  })

  it('does not move for a frame that appends nothing', () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], T0)
    vi.advanceTimersByTime(1000)
    const before = version()

    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 1]])], T0 + 1000)
    vi.advanceTimersByTime(1000)

    expect(version()).toBe(before)
  })
})

describe('useBenchSeries', () => {
  /** Ten samples a second for the 20 s up to T0 + 20 s: values are the sample index. */
  const steady = (): BenchDeviceRecent[] => {
    const frames: BenchDeviceRecent[] = []
    for (let from = 0; from < 200; from += 100) {
      const samples = Array.from(
        { length: 100 },
        (_, i) => [T0 + (from + i + 1) * 100, from + i + 1] as const
      )
      frames.push(device('d', 's', samples))
    }
    return frames
  }

  it('returns nothing for no device, no signal or an unknown series', () => {
    const empty = { values: [], last: null, lastArrival: null, rateHz: null, unit: null }
    expect(renderHook(() => useBenchSeries(null, 's')).result.current).toEqual(empty)
    expect(renderHook(() => useBenchSeries('d', null)).result.current).toEqual(empty)
    expect(renderHook(() => useBenchSeries('d', 's')).result.current).toEqual(empty)
  })

  it('returns the last 8 s behind the newest point, the last point and a rate', () => {
    steady().forEach((frame, i) => benchSampleRing.ingest(SCOPE, [frame], 500 + i))
    const { result } = renderHook(() => useBenchSeries('d', 's'))

    expect(result.current.values).toHaveLength(80)
    expect(result.current.values[0]).toBe(121)
    expect(result.current.values[79]).toBe(200)
    expect(result.current.last).toEqual({ t: T0 + 20_000, v: 200 })
    expect(result.current.lastArrival).toBe(501)
    expect(result.current.rateHz).toBe(10)
  })

  it('takes another window length', () => {
    steady().forEach((frame) => benchSampleRing.ingest(SCOPE, [frame], 1))
    const { result } = renderHook(() => useBenchSeries('d', 's', 2000))

    expect(result.current.values).toHaveLength(20)
  })

  it('has no rate under two points', () => {
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 4]])], 1)
    const { result } = renderHook(() => useBenchSeries('d', 's'))

    expect(result.current.values).toEqual([4])
    expect(result.current.rateHz).toBeNull()
  })
})

describe('useBenchSeries and the version counter', () => {
  it('re-reads when the version counter moves', () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    benchSampleRing.reset()
    const { result } = renderHook(() => useBenchSeries('d', 's'))
    expect(result.current.last).toBeNull()

    act(() => {
      benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 7]])], T0)
      vi.advanceTimersByTime(250)
    })
    expect(result.current.last).toEqual({ t: T0, v: 7 })

    act(() => benchSampleRing.reset())
    expect(result.current.last).toBeNull()
  })

  it('draws again only when its own series was fed', () => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
    benchSampleRing.reset()
    let renders = 0
    const { result } = renderHook(() => {
      renders += 1
      return useBenchSeries('d', 's')
    })
    act(() => {
      benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0, 7]])], T0)
      vi.advanceTimersByTime(250)
    })
    const drawn = renders
    const before = result.current

    act(() => {
      benchSampleRing.ingest(SCOPE, [device('other', 's', [[T0, 1]])], T0)
      vi.advanceTimersByTime(250)
    })

    expect(renders).toBe(drawn)
    expect(result.current).toBe(before)
  })
})
