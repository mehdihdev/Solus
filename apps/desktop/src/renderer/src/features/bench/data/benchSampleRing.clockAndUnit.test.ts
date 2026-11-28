// SOLUSDEV-330 P2 fixes (DD-data-layer): a device clock that steps back, the unit of a series and
// the signals the ring holds for a device (live-bench.md Appendix B, "The ring").
import { renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import {
  RING_CLOCK_STEP_MS,
  RING_MAX_SERIES,
  benchSampleRing,
  useBenchRingVersion,
  useBenchSeries
} from './benchSampleRing'

const SCOPE = 'scope-a'
const T0 = Date.parse('2026-11-18T10:00:00.000Z')

/** One device with one signal; `samples` are `[t ms, value, unit?]`. */
const device = (
  id: string,
  signal: string,
  samples: readonly (readonly [number, number, string?])[]
): BenchDeviceRecent => ({
  device_id: id,
  resolved_entity_id: null,
  signals: [
    {
      signal,
      points: samples.map(([t, value, unit]) => ({
        timestamp: new Date(t).toISOString(),
        value,
        ...(unit === undefined ? {} : { unit })
      }))
    }
  ]
})
const times = (deviceId: string, signal: string): number[] =>
  (benchSampleRing.series(deviceId, signal)?.points ?? []).map((p) => p.t)

beforeEach(() => {
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  benchSampleRing.reset()
})

describe('a device clock that steps back', () => {
  it('states the step it allows', () => {
    expect(RING_CLOCK_STEP_MS).toBe(5000)
  })

  it('follows a series again after its device clock restarts', () => {
    benchSampleRing.ingest(
      SCOPE,
      [
        device('board', 'a0', [
          [600_000, 1],
          [600_010, 2]
        ])
      ],
      1
    )
    benchSampleRing.ingest(
      SCOPE,
      [
        device('board', 'a0', [
          [600_000, 1],
          [600_010, 2],
          [100, 3],
          [120, 4]
        ])
      ],
      2
    )
    expect(times('board', 'a0')).toEqual([100, 120])
    expect(benchSampleRing.series('board', 'a0')?.lastArrival).toBe(2)

    benchSampleRing.ingest(
      SCOPE,
      [
        device('board', 'a0', [
          [600_010, 2],
          [100, 3],
          [120, 4],
          [140, 5]
        ])
      ],
      3
    )
    expect(times('board', 'a0')).toEqual([100, 120, 140])
    expect(benchSampleRing.series('board', 'a0')?.lastArrival).toBe(3)
  })
})

describe('a frame that spans a device clock restart', () => {
  it('a first frame that spans a restart keeps the points after it', () => {
    benchSampleRing.ingest(
      SCOPE,
      [
        device('board', 'a0', [
          [600_000, 1],
          [100, 3],
          [120, 4]
        ])
      ],
      1
    )

    expect(times('board', 'a0')).toEqual([100, 120])
  })

  it('a repeated frame after a restart appends nothing', () => {
    const spanning = device('board', 'a0', [
      [600_000, 1],
      [600_010, 2],
      [100, 3],
      [120, 4]
    ])
    benchSampleRing.ingest(SCOPE, [device('board', 'a0', [[600_010, 2]])], 1)
    benchSampleRing.ingest(SCOPE, [spanning], 2)
    benchSampleRing.ingest(SCOPE, [device('board', 'a0', [[140, 5]])], 3)
    const version = useBenchRingVersion.getState().version
    const before = benchSampleRing.series('board', 'a0')

    benchSampleRing.ingest(SCOPE, [spanning], 4)

    expect(benchSampleRing.series('board', 'a0')).toBe(before)
    expect(before?.lastArrival).toBe(3)
    expect(useBenchRingVersion.getState().version).toBe(version)
  })

  it('drops a step back up to the allowed step as late points, and starts again past it', () => {
    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0 + 10_000, 1]])], 1)

    benchSampleRing.ingest(SCOPE, [device('d', 's', [[T0 + 10_000 - RING_CLOCK_STEP_MS, 2]])], 2)
    expect(times('d', 's')).toEqual([T0 + 10_000])
    expect(benchSampleRing.series('d', 's')?.lastArrival).toBe(1)

    benchSampleRing.ingest(
      SCOPE,
      [device('d', 's', [[T0 + 10_000 - RING_CLOCK_STEP_MS - 1, 3]])],
      3
    )
    expect(times('d', 's')).toEqual([T0 + 10_000 - RING_CLOCK_STEP_MS - 1])
    expect(benchSampleRing.series('d', 's')?.lastArrival).toBe(3)
  })
})

describe('the unit of a series', () => {
  it('keeps the unit of the newest sample, and none when the sample states none', () => {
    benchSampleRing.ingest(SCOPE, [device('arm', 'position', [[T0, Math.PI / 2, 'rad']])], 1)
    expect(benchSampleRing.series('arm', 'position')?.unit).toBe('rad')
    expect(renderHook(() => useBenchSeries('arm', 'position')).result.current.unit).toBe('rad')

    benchSampleRing.ingest(SCOPE, [device('arm', 'position', [[T0 + 10, 90, 'deg']])], 2)
    expect(benchSampleRing.series('arm', 'position')?.unit).toBe('deg')

    benchSampleRing.ingest(SCOPE, [device('arm', 'position', [[T0 + 20, 91]])], 3)
    expect(benchSampleRing.series('arm', 'position')?.unit).toBeNull()
  })

  it('a frame that appends nothing keeps the unit, and an unknown series has none', () => {
    benchSampleRing.ingest(SCOPE, [device('arm', 'position', [[T0, 1, 'rad']])], 1)
    benchSampleRing.ingest(SCOPE, [device('arm', 'position', [[T0, 1, 'deg']])], 2)

    expect(benchSampleRing.series('arm', 'position')?.unit).toBe('rad')
    expect(renderHook(() => useBenchSeries('arm', 'other')).result.current.unit).toBeNull()
  })
})

describe('the signals the ring holds for a device', () => {
  it('lists each signal the ring holds a series for, and nothing for an unknown device', () => {
    benchSampleRing.ingest(
      SCOPE,
      [device('arm', 'b', [[T0, 1]]), device('arm', 'a', [[T0, 1]]), device('leg', 'c', [[T0, 1]])],
      1
    )

    expect([...benchSampleRing.signals('arm')].sort()).toEqual(['a', 'b'])
    expect(benchSampleRing.signals('leg')).toEqual(['c'])
    expect(benchSampleRing.signals('nobody')).toEqual([])
  })

  it('forgets a series that was evicted, and everything on a new scope or a reset', () => {
    const many = Array.from({ length: RING_MAX_SERIES }, (_, i) => device(`d${i}`, 's', [[T0, 1]]))
    benchSampleRing.ingest(SCOPE, [device('first', 's', [[T0, 1]]), ...many], 1)
    expect(benchSampleRing.signals('first')).toEqual([])
    expect(benchSampleRing.signals('d1')).toEqual(['s'])

    benchSampleRing.ingest('scope-b', [], 2)
    expect(benchSampleRing.signals('d1')).toEqual([])

    benchSampleRing.ingest('scope-b', [device('arm', 'a', [[T0, 1]])], 3)
    benchSampleRing.reset()
    expect(benchSampleRing.signals('arm')).toEqual([])
  })
})
