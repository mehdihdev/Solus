/**
 * A lidar part's window (live-bench.md §6, "Lidar"): a part with a channel of display `scan` or
 * `points`. A scan source feeds the body (P5 gives the app none, so it reads `noScan`): a polar
 * scan is drawn on a 2D canvas in `--ok` on `--bg`, a point cloud in a 3D viewer loaded only when
 * one arrives. The closest object and its trace come from the part's `closest_range` signal in
 * the ring, as a scalar window reads its signal. The window draws; it judges nothing. Under a
 * recording (P6, the session view's scan context) it draws the scan at the playhead instead, with
 * the recorded rate and point count on its own line and no wall-clock freshness.
 */
import { lazy, Suspense, useContext, useEffect, useRef, useState, type JSX } from 'react'
import { BenchRealtimeContext } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { PartSignal, PartView } from '../benchScreen.types'
import { clockWord } from '../data/benchClockWords'
import { useBenchSeries } from '../data/benchSampleRing'
import {
  RecordedScanContext,
  useRecordedScan,
  type RecordedScanPlayback
} from '../media/recordedScanPlayback'
import { useRobotStream, type RobotHookDeps } from '../robotlink/useRobotStream'
import type { PartWindowProps } from './ActuatorWindow'
import { BenchPlot, BenchWindowFrame } from './BenchWindowFrame'
import {
  seriesInUnit,
  useLinkVia,
  usePartFreshness,
  usePartSignals,
  useWindowClock,
  windowRate
} from './benchWindowData'
import { freshnessOf, type Freshness } from './benchStateLines'
import { drawScan, scanPointCount, scanRateHz, type LidarScan, type ScanSource } from './lidarScan'
import { MeasureLimitForm } from './MeasureLimitForm'
import { unmetLimitKeys } from './measureLimitKeys'

const LazyPointsView = lazy(() =>
  import('./LidarPointsView').then((module) => ({ default: module.LidarPointsView }))
)

export type LidarWindowProps = PartWindowProps & { source?: ScanSource; robot?: RobotHookDeps }

type PolarScan = Extract<LidarScan, { kind: 'scan' }>

const CLOSEST_RANGE = 'closest_range'
const METRES = 'm'
/** The side of the scan canvas, in px; the sheet scales it to the window's width. */
const CANVAS_SIDE_PX = 240
/** How many of the newest arrivals the scan rate is read from. */
const RATE_ARRIVALS = 10

interface ScanFeed {
  source: ScanSource | undefined
  scan: LidarScan | null
  arrivals: readonly number[]
}

/** The newest scan a source delivered and when the newest ones arrived (ms). */
function useScanFeed(source: ScanSource | undefined): ScanFeed {
  const [feed, setFeed] = useState<ScanFeed>({ source, scan: null, arrivals: [] })
  useEffect(() => {
    if (!source) return
    return source.subscribe((scan) => {
      const arrival = Date.now()
      setFeed((last) => ({
        source,
        scan,
        arrivals: [...(last.source === source ? last.arrivals : []), arrival].slice(-RATE_ARRIVALS)
      }))
    })
  }, [source])
  // A feed that belongs to another source reads as empty.
  return feed.source === source ? feed : { source, scan: null, arrivals: [] }
}

const isClosestRange = (signal: PartSignal): boolean =>
  signal.signal === CLOSEST_RANGE || signal.signal.endsWith(`.${CLOSEST_RANGE}`)

interface Closest {
  /** The newest closest range in metres, else null. */
  metres: number | null
  values: number[]
}

/** The part's `closest_range` series from the ring, in metres; none when it is no length. */
function useClosest(signals: readonly PartSignal[]): Closest {
  const signal = signals.find(isClosestRange) ?? null
  const series = useBenchSeries(signal?.deviceId ?? null, signal?.signal ?? null)
  const shown = seriesInUnit(series, METRES)
  return shown.comparable
    ? { metres: shown.last, values: shown.values }
    : { metres: null, values: [] }
}

function colourOf(style: CSSStyleDeclaration, name: string): string {
  return style.getPropertyValue(name).trim()
}

function LidarScanCanvas({ scan }: { scan: PolarScan }): JSX.Element {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const element = canvas.current
    const context = element?.getContext('2d')
    if (!element || !context) return
    const style = getComputedStyle(element)
    drawScan(context, scan, { dot: colourOf(style, '--ok'), background: colourOf(style, '--bg') })
  }, [scan])
  return (
    <canvas
      ref={canvas}
      className="bench-lidar__canvas"
      width={CANVAS_SIDE_PX}
      height={CANVAS_SIDE_PX}
      role="img"
      aria-label={BENCH_COPY.window.kinds.lidar}
    />
  )
}

/** The Set limits form (P5-12) while the part's check lists an unmet measure limit; the project is
 *  the bench's realtime source's (the window's props carry none). */
function LidarLimits({
  partId,
  check
}: Pick<LidarWindowProps, 'check'> & { partId: string }): JSX.Element | null {
  const projectId = useContext(BenchRealtimeContext)?.project ?? null
  const missing = unmetLimitKeys(check)
  if (projectId === null || missing.length === 0) return null
  return <MeasureLimitForm projectId={projectId} partId={partId} missing={missing} />
}

function ScanView({ scan, recorded }: { scan: LidarScan | null; recorded: boolean }): JSX.Element {
  if (scan === null) {
    const empty = recorded ? BENCH_COPY.lidar.noScanAtPlayhead : BENCH_COPY.lidar.noScan
    return <p className="bench-window__empty">{empty}</p>
  }
  if (scan.kind === 'scan') return <LidarScanCanvas scan={scan} />
  return (
    <Suspense fallback={null}>
      <LazyPointsView xyz={scan.xyz} />
    </Suspense>
  )
}

/** The run's recorded scans of the part: a device key the run holds a lidar segment of. */
function useRecordedLidar(view: PartView): RecordedScanPlayback | null {
  const sensors = useContext(RecordedScanContext)?.sensors ?? null
  const keys = view.device_keys
  const named = (key: string): boolean =>
    sensors?.some((s) => s.kind === 'lidar' && s.device_id === key) ?? false
  return useRecordedScan(keys.find(named) ?? keys[0] ?? null)
}

/** The recorded scan's rate and points (the frame's footer reads the recording's line). */
function RecordedScanLine({ recorded }: { recorded: RecordedScanPlayback }): JSX.Element | null {
  if (recorded.scan === null) return null
  const text = BENCH_COPY.lidar.footer(recorded.rateHz, scanPointCount(recorded.scan))
  return <p className="bench-window__line bench-lidar__recorded">{text}</p>
}

/** After a scan the frame's freshness is the scan's own; before one, the ring's. */
function frameFreshness(
  feed: ScanFeed,
  now: number,
  ring: Freshness,
  hasSignals: boolean
): Freshness | undefined {
  if (feed.scan !== null) return freshnessOf(feed.arrivals[feed.arrivals.length - 1] ?? null, now)
  return hasSignals ? ring : undefined
}

/** The window's own source, else a robot computer's live scans of the part (P10), else none. */
function useLwRobotScans(props: LidarWindowProps, recorded: boolean): ScanSource | undefined {
  const project = useContext(BenchRealtimeContext)?.project ?? null
  const ask = { projectId: props.source || recorded ? null : project, partId: props.part.partId }
  const robot = useRobotStream({ ...ask, want: 'lidar' }, props.robot)
  return props.source ?? robot?.scans
}

export function LidarWindow(props: LidarWindowProps): JSX.Element {
  const { part, span, link, findings, mountedAt, onJump } = props
  const signals = usePartSignals(part.view)
  const closest = useClosest(signals)
  const recorded = useRecordedLidar(part.view)
  const feed = useScanFeed(useLwRobotScans(props, recorded !== null))
  const now = useWindowClock()
  const ringFreshness = usePartFreshness(signals)
  const via = useLinkVia(link)
  const rate = windowRate(link)
  const footer =
    feed.scan === null
      ? BENCH_COPY.window.footer(rate, link?.dropped ?? null, via, clockWord(link))
      : BENCH_COPY.lidar.footer(scanRateHz(feed.arrivals), scanPointCount(feed.scan))
  return (
    <BenchWindowFrame
      kind="lidar"
      title={BENCH_COPY.window.part(part.view.name, part.view.model)}
      span={span}
      partIds={[part.partId]}
      findingIds={findings.map((finding) => finding.id)}
      freshness={
        recorded ? undefined : frameFreshness(feed, now, ringFreshness, signals.length > 0)
      }
      identifying={part.view.status.kind === 'identifying'}
      rateHz={rate}
      footer={footer}
      enteredAt={part.addedAt}
      mountedAt={mountedAt}
      onJump={onJump}
    >
      <ScanView scan={recorded ? recorded.scan : feed.scan} recorded={recorded !== null} />
      {recorded && <RecordedScanLine recorded={recorded} />}
      {closest.metres !== null && (
        <p className="bench-window__line">{BENCH_COPY.lidar.closest(closest.metres)}</p>
      )}
      {closest.values.length > 0 && <BenchPlot values={closest.values} range={null} band={null} />}
      <LidarLimits partId={part.partId} check={props.check} />
    </BenchWindowFrame>
  )
}
