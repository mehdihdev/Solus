// SOLUSDEV-330 P4-04: a ring per recorded session (spec 1.16; live-bench.md Appendix B). Every
// ring made by `createBenchSampleRing()` holds its own series and its own version store; the live
// ring stays the module's `benchSampleRing`, read by `useBenchRingVersion` and by every reader
// outside a `BenchRingContext`.
import { act, renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import {
  BenchRingContext,
  benchSampleRing,
  createBenchSampleRing,
  useBenchRing,
  useBenchRingVersion,
  useBenchSeries,
  type BenchSampleRing
} from './benchSampleRing'

const SCOPE = 'scope-a'
const T0 = Date.parse('2026-11-18T10:00:00.000Z')
/** Past the version counter's 250 ms throttle, so every feed below bumps once. */
const PAST_THROTTLE_MS = 1000

const device = (id: string, signal: string, t: number, v: number): BenchDeviceRecent => ({
  device_id: id,
  resolved_entity_id: null,
  signals: [{ signal, points: [{ timestamp: new Date(t).toISOString(), value: v }] }]
})

const valuesOf = (ring: BenchSampleRing, deviceId: string, signal: string): number[] =>
  (ring.series(deviceId, signal)?.points ?? []).map((point) => point.v)

const versionOf = (ring: BenchSampleRing): number => ring.useVersion.getState().version

/** Feeds one point and lets the ring's throttled version bump land. */
function feed(ring: BenchSampleRing, t: number, v: number, deviceId = 'd', signal = 's'): void {
  act(() => {
    ring.ingest(SCOPE, [device(deviceId, signal, t, v)], t)
    vi.advanceTimersByTime(PAST_THROTTLE_MS)
  })
}

function inRing(ring: BenchSampleRing, driven: 'live' | 'recording' = 'recording') {
  return function Provider({ children }: { children: ReactNode }) {
    return createElement(BenchRingContext.Provider, { value: { ring, driven } }, children)
  }
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(T0)
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  benchSampleRing.reset()
})
afterEach(() => vi.useRealTimers())

describe('createBenchSampleRing', () => {
  it('makes rings that hold separate series and separate versions', () => {
    const first = createBenchSampleRing()
    const second = createBenchSampleRing()

    feed(first, T0, 1)
    feed(second, T0, 7)
    feed(second, T0 + 20, 8)

    expect(valuesOf(first, 'd', 's')).toEqual([1])
    expect(valuesOf(second, 'd', 's')).toEqual([7, 8])
    expect(first.useVersion).not.toBe(second.useVersion)
    expect(first.signals('d')).toEqual(['s'])
  })

  it('leaves the other ring and the live ring untouched when one is fed', () => {
    const fed = createBenchSampleRing()
    const other = createBenchSampleRing()
    const liveBefore = versionOf(benchSampleRing)
    const otherBefore = versionOf(other)

    feed(fed, T0, 3)

    expect(other.series('d', 's')).toBeNull()
    expect(benchSampleRing.series('d', 's')).toBeNull()
    expect(versionOf(other)).toBe(otherBefore)
    expect(versionOf(benchSampleRing)).toBe(liveBefore)
  })

  it('resets only the ring it is called on', () => {
    const first = createBenchSampleRing()
    const second = createBenchSampleRing()
    feed(first, T0, 1)
    feed(second, T0, 2)
    feed(benchSampleRing, T0, 3)

    act(() => first.reset())

    expect(first.series('d', 's')).toBeNull()
    expect(valuesOf(second, 'd', 's')).toEqual([2])
    expect(valuesOf(benchSampleRing, 'd', 's')).toEqual([3])
  })

  it('bumps a ring’s own version store only on its own feeds', () => {
    const ring = createBenchSampleRing()
    const before = versionOf(ring)

    feed(benchSampleRing, T0, 1)
    expect(versionOf(ring)).toBe(before)

    feed(ring, T0, 1)
    expect(versionOf(ring)).toBe(before + 1)
  })
})

describe('the live ring', () => {
  it('keeps useBenchRingVersion as its own version store', () => {
    const ring = createBenchSampleRing()
    expect(useBenchRingVersion).toBe(benchSampleRing.useVersion)
    const before = useBenchRingVersion.getState().version

    feed(ring, T0, 1)
    expect(useBenchRingVersion.getState().version).toBe(before)

    feed(benchSampleRing, T0, 1)
    expect(useBenchRingVersion.getState().version).toBe(before + 1)
  })

  it('is still cleared by a change of account, and a factory ring is not the one cleared', () => {
    const ring = createBenchSampleRing()
    feed(benchSampleRing, T0, 1)
    feed(ring, T0, 2)

    act(() => useAuthStore.setState({ user: { email: 'ben@example.test' } }))

    expect(benchSampleRing.series('d', 's')).toBeNull()
    expect(valuesOf(ring, 'd', 's')).toEqual([2])
  })
})

describe('reading through BenchRingContext', () => {
  it('reads the nearest context’s ring, and its version moves the read', () => {
    const ring = createBenchSampleRing()
    feed(benchSampleRing, T0, 100)
    feed(ring, T0, 5)
    const { result } = renderHook(() => useBenchSeries('d', 's'), { wrapper: inRing(ring) })

    expect(result.current.values).toEqual([5])

    feed(ring, T0 + 20, 6)
    expect(result.current.values).toEqual([5, 6])
    feed(benchSampleRing, T0 + 20, 101)
    expect(result.current.values).toEqual([5, 6])
  })

  it('reads the live ring with no context', () => {
    const ring = createBenchSampleRing()
    feed(ring, T0, 5)
    feed(benchSampleRing, T0, 100)
    const { result } = renderHook(() => useBenchSeries('d', 's'))

    expect(result.current.values).toEqual([100])
  })

  it('answers the context value, and the live ring driven live with none', () => {
    const ring = createBenchSampleRing()
    const inside = renderHook(() => useBenchRing(), { wrapper: inRing(ring) })
    const outside = renderHook(() => useBenchRing())

    expect(inside.result.current).toEqual({ ring, driven: 'recording' })
    expect(outside.result.current.ring).toBe(benchSampleRing)
    expect(outside.result.current.driven).toBe('live')
  })
})
