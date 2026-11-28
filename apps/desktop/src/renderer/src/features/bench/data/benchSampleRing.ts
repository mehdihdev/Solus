/**
 * The client ring (live-bench.md Appendix B): the recent samples of every series the bench has
 * been handed, kept across socket loss, a session ending and a token refresh, so a part that
 * stopped can still read `last data 4 s ago`. `BenchRealtime.tsx` is the live ring's only feeder;
 * a recorded session's replay makes a ring of its own (`createBenchSampleRing`) and provides it
 * through `BenchRingContext`, so it never writes into the live ring.
 *
 * It filters nothing by wall clock (a board that dates its samples 1970 is kept) and detects
 * nothing: it stores what arrived and when it arrived.
 */
import { createContext, useContext, useMemo } from 'react'
import { create, useStore, type StoreApi, type UseBoundStore } from 'zustand'
import type { BenchDeviceRecent, BenchSignalSeries } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import type { RingPoint, RingSeries } from '../benchScreen.types'

export const RING_MAX_POINTS = 2048
export const RING_MAX_AGE_MS = 120_000
export const RING_MAX_SERIES = 1024
/** A series whose last arrival is older than this is drawn as stopped. */
export const RING_STALE_MS = 3000
/** A device clock that steps back by more than this restarted (or wrapped): its series starts
 * again from the new clock. A smaller step is a late point and is dropped. */
export const RING_CLOCK_STEP_MS = 5000

/** The version counter moves at most once per this: four times a second. */
const NOTIFY_MS = 250
const RATE_WINDOW_MS = 5000
const DEFAULT_WINDOW_MS = 8000

export interface BenchSeriesWindow {
  /** The values of the last `windowMs` behind the newest point, oldest first. */
  values: number[]
  last: RingPoint | null
  /** When the newest point arrived here (the caller's clock), else null. */
  lastArrival: number | null
  /** Points of the last 5 s divided by 5; null under two points. */
  rateHz: number | null
  /** The unit the newest point arrived in, else null. */
  unit: string | null
}

/** A ring's version store: bumped when the ring changed; `useBenchSeries` re-reads on it. */
export type RingVersionStore = UseBoundStore<StoreApi<{ version: number }>>

/** One ring (spec 1.16): its own series, its own scope and its own version store. */
export interface BenchSampleRing {
  ingest: (scope: string, devices: readonly BenchDeviceRecent[], receivedAt: number) => void
  series: (deviceId: string, signal: string) => RingSeries | null
  /** The signals the ring holds a series for, for one device. */
  signals: (deviceId: string) => readonly string[]
  /** Forget everything at once: no series of the previous scope stays readable. */
  reset: () => void
  useVersion: RingVersionStore
}

const keyOf = (deviceId: string, signal: string): string => `${deviceId}\u0000${signal}`

/** Moves one ring's version store at most once per `NOTIFY_MS`. */
class VersionNotifier {
  readonly store: RingVersionStore = create<{ version: number }>()(() => ({ version: 0 }))
  private pending: ReturnType<typeof setTimeout> | null = null
  private bumpedAt = Number.NEGATIVE_INFINITY

  bump(): void {
    this.bumpedAt = Date.now()
    this.store.setState((state) => ({ version: state.version + 1 }))
  }

  notify(): void {
    if (this.pending !== null) return
    const wait = Math.min(NOTIFY_MS, this.bumpedAt + NOTIFY_MS - Date.now())
    if (wait <= 0) {
      this.bump()
      return
    }
    this.pending = setTimeout(() => {
      this.pending = null
      this.bump()
    }, wait)
  }

  /** Drops a bump still waiting, then bumps at once. */
  bumpNow(): void {
    if (this.pending !== null) clearTimeout(this.pending)
    this.pending = null
    this.bump()
  }
}

interface FramePoint extends RingPoint {
  unit: string | null
}

/** The usable points of a frame, in arrival order, from its last clock restart on. */
function framePoints(series: BenchSignalSeries): FramePoint[] {
  const usable: FramePoint[] = []
  for (const point of series.points) {
    const t = Date.parse(point.timestamp)
    if (Number.isFinite(t) && Number.isFinite(point.value))
      usable.push({ t, v: point.value, unit: point.unit ?? null })
  }
  const restart = usable.findLastIndex(
    (point, index) => index > 0 && point.t < usable[index - 1].t - RING_CLOCK_STEP_MS
  )
  return usable.slice(Math.max(restart, 0))
}

/** The points newer than `after`, each newer than the one before it. */
function newerPoints(points: readonly FramePoint[], after: number): FramePoint[] {
  const fresh: FramePoint[] = []
  let last = after
  for (const point of points) {
    if (point.t <= last) continue
    fresh.push(point)
    last = point.t
  }
  return fresh
}

function trimmed(points: readonly RingPoint[]): RingPoint[] {
  const oldest = points[points.length - 1].t - RING_MAX_AGE_MS
  const young = points.findIndex((point) => point.t >= oldest)
  return points.slice(Math.max(young, points.length - RING_MAX_POINTS))
}

/** The series one ring holds, and the scope they belong to. */
class RingTable {
  /** Insertion order is feed order: the first key is the least recently fed series. */
  private readonly table = new Map<string, RingSeries>()
  /** The device and signal of every key in `table`, and the signals held per device. */
  private readonly names = new Map<string, readonly [deviceId: string, signal: string]>()
  private readonly byDevice = new Map<string, Set<string>>()
  private scope: string | null = null

  series(deviceId: string, signal: string): RingSeries | null {
    return this.table.get(keyOf(deviceId, signal)) ?? null
  }

  signals(deviceId: string): readonly string[] {
    return [...(this.byDevice.get(deviceId) ?? [])]
  }

  /** Appends the frame's newer points; a frame whose clock went back past the allowed step (a
   * board restart, a wrap) starts the series again from the new clock. */
  feed(deviceId: string, series: BenchSignalSeries, receivedAt: number): boolean {
    const key = keyOf(deviceId, series.signal)
    const before = this.table.get(key)?.points ?? []
    const lastT = before.length > 0 ? before[before.length - 1].t : Number.NEGATIVE_INFINITY
    const segment = framePoints(series)
    const newest = segment[segment.length - 1]
    const restarted = newest !== undefined && newest.t < lastT - RING_CLOCK_STEP_MS
    const fresh = newerPoints(segment, restarted ? Number.NEGATIVE_INFINITY : lastT)
    if (fresh.length === 0) return false
    const points = fresh.map(({ t, v }) => ({ t, v }))
    this.table.delete(key)
    this.table.set(key, {
      points: trimmed(restarted ? points : [...before, ...points]),
      lastArrival: receivedAt,
      unit: fresh[fresh.length - 1].unit
    })
    this.names.set(key, [deviceId, series.signal])
    this.byDevice.set(deviceId, (this.byDevice.get(deviceId) ?? new Set()).add(series.signal))
    return true
  }

  evict(): void {
    for (const key of this.table.keys()) {
      if (this.table.size <= RING_MAX_SERIES) return
      this.forget(key)
    }
  }

  /** Clears the table when `scope` differs from the last; true when that dropped a series. */
  enterScope(scope: string): boolean {
    if (scope === this.scope) return false
    const held = this.table.size > 0
    this.clear()
    this.scope = scope
    return held
  }

  reset(): void {
    this.clear()
    this.scope = null
  }

  private forget(key: string): void {
    this.table.delete(key)
    const [deviceId, signal] = this.names.get(key) ?? []
    this.names.delete(key)
    if (deviceId === undefined || signal === undefined) return
    const held = this.byDevice.get(deviceId)
    held?.delete(signal)
    if (held?.size === 0) this.byDevice.delete(deviceId)
  }

  private clear(): void {
    this.table.clear()
    this.names.clear()
    this.byDevice.clear()
  }
}

/** A ring of its own: the live ring below, or one per recorded session's replay (spec 1.16). */
export function createBenchSampleRing(): BenchSampleRing {
  const table = new RingTable()
  const version = new VersionNotifier()
  const ingest = (scope: string, devices: readonly BenchDeviceRecent[], at: number): void => {
    let changed = table.enterScope(scope)
    for (const device of devices) {
      for (const series of device.signals) {
        changed = table.feed(device.device_id, series, at) || changed
      }
    }
    if (!changed) return
    table.evict()
    version.notify()
  }
  return {
    ingest,
    series: (deviceId, signal) => table.series(deviceId, signal),
    signals: (deviceId) => table.signals(deviceId),
    reset: () => {
      table.reset()
      version.bumpNow()
    },
    useVersion: version.store
  }
}

/** The live ring: `BenchRealtime.tsx` is its only feeder. */
export const benchSampleRing = createBenchSampleRing()
/** The live ring's version store (the screen and every reader outside a replay read it). */
export const useBenchRingVersion = benchSampleRing.useVersion

/** The ring a subtree reads, and whether the live bench or a recording feeds it. */
export interface BenchRingScope {
  ring: BenchSampleRing
  driven: 'live' | 'recording'
}

export const BenchRingContext = createContext<BenchRingScope>({
  ring: benchSampleRing,
  driven: 'live'
})

/** The nearest `BenchRingContext`'s value; the live ring, driven live, with none. */
export function useBenchRing(): BenchRingScope {
  return useContext(BenchRingContext)
}

const NO_SERIES: BenchSeriesWindow = {
  values: [],
  last: null,
  lastArrival: null,
  rateHz: null,
  unit: null
}

function windowOf(found: RingSeries | null, windowMs: number): BenchSeriesWindow {
  if (!found || found.points.length === 0) return NO_SERIES
  const last = found.points[found.points.length - 1]
  const within = (ms: number): RingPoint[] => found.points.filter((p) => p.t > last.t - ms)
  const recent = within(RATE_WINDOW_MS).length
  return {
    values: within(windowMs).map((point) => point.v),
    last,
    lastArrival: found.lastArrival,
    rateHz: recent < 2 ? null : recent / (RATE_WINDOW_MS / 1000),
    unit: found.unit ?? null
  }
}

/** One series' recent window; `windowMs` and the rate are measured behind its newest point. */
export function useBenchSeries(
  deviceId: string | null,
  signal: string | null,
  windowMs: number = DEFAULT_WINDOW_MS
): BenchSeriesWindow {
  // The store re-runs this read when the version moves. A fed series is a new object and an
  // unfed one keeps its identity, so only the windows whose own series changed draw again.
  const { ring } = useBenchRing()
  const found = useStore(ring.useVersion, () =>
    deviceId === null || signal === null ? null : ring.series(deviceId, signal)
  )
  return useMemo(() => windowOf(found, windowMs), [found, windowMs])
}

// A sign-out or an account switch on a shared machine leaves no sample of the previous person's.
useAuthStore.subscribe((state, previous) => {
  if (state.status === previous.status && state.user?.email === previous.user?.email) return
  benchSampleRing.reset()
})
