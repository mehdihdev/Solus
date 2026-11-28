/**
 * What the part windows share beside the frame they sit in (live-bench.md §6): the window clock,
 * the part's signals and freshness from the one realtime source and the ring, the shown signal,
 * its numbers in the declared unit, and the plot's ranges. Hooks and pure helpers only: the
 * components that draw them are in `BenchWindowFrame` and `BenchSignalSelect`.
 */
import { useContext, useEffect, useMemo, useState } from 'react'
import { useStore } from 'zustand'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useDeviceStore } from '../../hardware/deviceStore'
import { BenchRealtimeContext } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { PartSignal, PartView, PartViewBound, SessionLink } from '../benchScreen.types'
import { resolvePartSignals } from '../data/benchPartSignals'
import {
  useBenchRing,
  useBenchSeries,
  type BenchRingScope,
  type BenchSampleRing,
  type BenchSeriesWindow
} from '../data/benchSampleRing'
import { channelQuantity } from '../layout/benchWindowKind'
import { convertUnit } from '../signalUnits'
import type { SignalOption } from './BenchSignalSelect'
import { formatAmount, freshnessOf, type Freshness } from './benchStateLines'

const CLOCK_MS = 1000
const NO_DEVICES: readonly BenchDeviceRecent[] = []

/** `now`, moved once a second while the window is mounted (for `last data 4 s ago`). */
export function useWindowClock(): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), CLOCK_MS)
    return () => clearInterval(timer)
  }, [])
  return now
}

/** The devices of the bench's one realtime source (the screen's provider), else none. */
export function useBenchDevices(): readonly BenchDeviceRecent[] {
  return useContext(BenchRealtimeContext)?.devices ?? NO_DEVICES
}

/**
 * A part's signals, as its select lists them: what the nearest ring holds (under a replay the
 * run's own ring, never the live one), with the nearest realtime source's devices.
 */
export function usePartSignals(view: PartView): PartSignal[] {
  const devices = useBenchDevices()
  const { ring } = useBenchRing()
  return useMemo(() => resolvePartSignals(view, devices, ring.signals), [view, devices, ring])
}

function latestArrival(ring: BenchSampleRing, signals: readonly PartSignal[]): number | null {
  let latest: number | null = null
  for (const { deviceId, signal } of signals) {
    if (deviceId === null) continue
    const arrival = ring.series(deviceId, signal)?.lastArrival ?? null
    if (arrival !== null && (latest === null || arrival > latest)) latest = arrival
  }
  return latest
}

/** Whether the ring holds a sample of any of the part's signals. */
const holdsAny = (ring: BenchSampleRing, signals: readonly PartSignal[]): boolean =>
  signals.some(
    ({ deviceId, signal }) =>
      deviceId !== null && (ring.series(deviceId, signal)?.points.length ?? 0) > 0
  )

/**
 * How recent the newest sample of any of the part's signals is, in the nearest ring. Under a
 * replay (`driven: 'recording'`) it is `fresh` while the run's ring holds one, else `none`, never
 * `stale`: that ring's arrival stamps are when the replay fed it, not when the data was recorded.
 */
export function usePartFreshness(signals: readonly PartSignal[]): Freshness {
  const now = useWindowClock()
  const { ring, driven } = useBenchRing()
  // Subscribing to the ring's version re-reads the arrivals whenever the ring moves.
  useStore(ring.useVersion, (state) => state.version)
  if (driven === 'recording') return holdsAny(ring, signals) ? { kind: 'fresh' } : { kind: 'none' }
  return freshnessOf(latestArrival(ring, signals), now)
}

/** One option per signal: its channel name as the value, its label as the text. */
export function signalOptions(signals: readonly PartSignal[]): SignalOption[] {
  return signals.map((signal) => ({
    value: signal.signal,
    label: signal.label,
    primary: signal.role === 'primary'
  }))
}

/** The stored pick, else the first primary signal, else the kind's own quantity, else the first. */
export function pickedSignal(
  options: readonly SignalOption[],
  pick: string | undefined,
  own: string | null
): string | null {
  const stored = options.find((option) => option.value === pick)
  const primary = options.find((option) => option.primary === true)
  const owned = own === null ? undefined : options.find((o) => channelQuantity(o.value) === own)
  return (stored ?? primary ?? owned ?? options[0])?.value ?? null
}

export interface ShownSignal {
  options: SignalOption[]
  /** The signal the window shows, else null (the part lists none). */
  signal: PartSignal | null
  series: BenchSeriesWindow
  /** The `commanded_<q>` series drawn under the shown one, else null. */
  commanded: BenchSeriesWindow | null
  freshness: Freshness
}

/** The signal a window shows (the stored pick, else the default) and its recent series. */
export function useShownSignal(
  signals: readonly PartSignal[],
  pick: string | undefined,
  own: string | null
): ShownSignal {
  const options = useMemo(() => signalOptions(signals), [signals])
  const value = pickedSignal(options, pick, own)
  const signal = signals.find((entry) => entry.signal === value) ?? null
  const deviceId = signal?.deviceId ?? null
  const series = useBenchSeries(deviceId, signal?.signal ?? null)
  const commanded = useBenchSeries(deviceId, signal?.commanded ?? null)
  const freshness = usePartFreshness(signals)
  return { options, signal, series, commanded: signal?.commanded ? commanded : null, freshness }
}

/** The board a link runs through: its headline on this machine, else its ref. */
export function useLinkVia(link: SessionLink | null): string | null {
  const ref = link?.device_ref ?? null
  const headline = useDeviceStore(
    (state) => state.devices.find((row) => ref !== null && row.device_ref === ref)?.headline
  )
  if (!link) return null
  return headline || (ref ?? link.source)
}

/**
 * The rate a part window reads: the link's count, else none. The ring's point density is the
 * density of a downsampled stream, never a device's rate.
 */
export const windowRate = (link: SessionLink | null): number | null => link?.rate_hz ?? null

export interface SeriesInUnit {
  values: number[]
  last: number | null
  /** The unit the numbers are in: the declared one, or the sample's own when it cannot convert. */
  unit: string | null
  /** False when the numbers are not in the declared unit: no band and no range apply to them. */
  comparable: boolean
}

/** A series in its channel's declared unit when its samples convert to it, else in their own. */
export function seriesInUnit(series: BenchSeriesWindow, declared: string | null): SeriesInUnit {
  const own = series.unit
  const last = series.last?.v ?? null
  if (own === null || declared === null || own === declared)
    return { values: series.values, last, unit: declared ?? own, comparable: true }
  const to = (v: number): number | null => convertUnit(v, own, declared)
  if (to(1) === null) return { values: series.values, last, unit: own, comparable: false }
  return {
    values: series.values.flatMap((v) => to(v) ?? []),
    last: last === null ? null : to(last),
    unit: declared,
    comparable: true
  }
}

/** A value as a window shows it, in the unit `seriesInUnit` gives, else `no data yet`. */
export function shownValue(series: BenchSeriesWindow, unit: string | null): string {
  const shown = seriesInUnit(series, unit)
  return shown.last === null ? BENCH_COPY.window.noData : formatAmount(shown.last, shown.unit)
}

export interface PlotRange {
  lo: number
  hi: number
}

/** The display range of a signal, or its band's, as the plot's range. */
export const plotRange = (
  range: { min: number; max: number } | null | undefined
): PlotRange | null => (range ? { lo: range.min, hi: range.max } : null)

/** A band with both edges, as the plot draws it; a one-sided bound is not a band. */
export const bandRange = (band: PartViewBound | null): PlotRange | null =>
  band && band.lo !== null && band.hi !== null ? { lo: band.lo, hi: band.hi } : null

export interface ShownPlot {
  values: number[]
  commanded?: number[]
  range: PlotRange | null
  band: PlotRange | null
}

/** A commanded series in the measured trace's unit (read in the declared unit when its samples
 *  state none), else undefined when it does not convert. */
function commandedIn(
  commanded: BenchSeriesWindow | null | undefined,
  declared: string | null,
  measuredUnit: string | null
): number[] | undefined {
  if (!commanded) return undefined
  const shown = seriesInUnit({ ...commanded, unit: commanded.unit ?? declared }, measuredUnit)
  return shown.comparable ? shown.values : undefined
}

/**
 * The plot of a shown signal, in the unit `seriesInUnit` gives. The band and the display range
 * are in the declared unit: they are drawn only under numbers in that unit. The commanded trace
 * (in the declared unit when its samples state none) is converted to the measured trace's unit,
 * and not drawn when it does not convert: two units never share one scale.
 */
export function shownPlot(shown: ShownSignal, band: PlotRange | null): ShownPlot {
  const unit = shown.signal?.unit ?? null
  const measured = seriesInUnit(shown.series, unit)
  return {
    values: measured.values,
    commanded: commandedIn(shown.commanded, unit, measured.unit),
    range: measured.comparable ? plotRange(shown.signal?.range) : null,
    band: measured.comparable ? band : null
  }
}

/** The frame's footer rule: Replay's line, `no data yet`, `last data`, else the window's own. */
export function footerText(
  freshness: Freshness | undefined,
  footer: string | null,
  driven: BenchRingScope['driven']
): string | null {
  if (driven === 'recording') return BENCH_COPY.session.drivenByRecording
  if (freshness?.kind === 'none') return BENCH_COPY.window.noData
  if (freshness?.kind === 'stale') return BENCH_COPY.window.lastData(freshness.ms)
  return footer
}
