/**
 * The session view's timeline (spec 1.15 V1, V3, V4, V6; live-bench.md §11a): a 150 px label
 * column, the axis with its ticks, the F tags and the hatched gap ranges, the playhead with its
 * time label, and the grouped one-line rows. It draws what it is given and fetches nothing: an open
 * row asks its parent through `onOpenRow` with the track's width as `points`; a collapsed row draws
 * its first signal from the overview, a collapsed group one summary trace of its rows' first
 * signals. Times count from `summary.started_at`, in ms; a window read with an earlier `t0` is
 * shifted onto that axis.
 */
import { useRef, useState, type JSX, type RefObject } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { FindingTag } from '../findings/FindingTag'
import type { RunOverviewRow, RunSignalWindow, SensorReference } from '../runs/runsApi'
import { RecordedFrameStrip } from './RecordedFrameStrip'
import {
  formatSessionClock,
  sessionTicks,
  type RecordedGroup,
  type RecordedRow
} from './recordedSessionModel'
import './recordedSession.css'

/** A finding's first occurrence on the axis. */
export interface RecordedTimelineTag {
  findingId: string
  fromMs: number
  toMs: number
}

/** Messages the recording does not hold at full rate. */
export interface RecordedTimelineGap {
  fromMs: number
  toMs: number
  count: number
}

export interface RecordedTimelineProps {
  /** The groups of `buildRecordedRows`. */
  rows: readonly RecordedGroup[]
  /** `summary.started_at`: a window read whose `t0` is earlier is drawn shifted onto this axis. */
  startedAt: string
  spanMs: number
  /** The overview's bucket width (`manifest.overview_bucket_ms`). */
  bucketMs: number
  playheadMs: number
  tags: readonly RecordedTimelineTag[]
  gaps: readonly RecordedTimelineGap[]
  /** The part ids of the open rows. */
  openRows: ReadonlySet<string>
  /** The window read of each open row, by part id, once it has come. */
  windows: ReadonlyMap<string, RunSignalWindow>
  onJump: (findingId: string) => void
  onOpenRow: (partId: string, points: number) => void
  onCloseRow: (partId: string) => void
  /** The run's video (P5): a camera row draws its frame strip and the video gaps from it. */
  video?: RecordedTimelineVideo
}

/** What a camera row needs of the run's video. */
export interface RecordedTimelineVideo {
  projectId: string
  runId: string
  /** The visible manifest's sensor rows. */
  sensors: readonly SensorReference[]
  /** `recording.sensor_gaps` on the axis; none when the visible manifest lists no camera row. */
  gaps: readonly RecordedTimelineGap[]
}

/** The width a trace is drawn at; the svg stretches it over the track. */
const TRACK_UNITS = 1000
const ROW_H = 18
const OPEN_ROW_H = 56
const TRACE_INSET = 2
const PERCENT = 100
const MAX_POINTS = 2000
/** The points asked when the track has no measured width yet. */
const DEFAULT_POINTS = 600

type TracePoint = readonly [number, number] | null

interface ValueRange {
  lo: number
  hi: number
}

const fraction = (t: number, spanMs: number): number =>
  spanMs > 0 ? Math.min(1, Math.max(0, t / spanMs)) : 0

const pct = (t: number, spanMs: number): string => `${fraction(t, spanMs) * PERCENT}%`

const widthPct = (from: number, to: number, spanMs: number): string =>
  `${(fraction(to, spanMs) - fraction(from, spanMs)) * PERCENT}%`

function yOf(v: number, range: ValueRange, h: number): number {
  const span = range.hi - range.lo || 1
  return h - TRACE_INSET - ((v - range.lo) / span) * (h - 2 * TRACE_INSET)
}

/** An svg path through the points; a null point breaks the line. */
function tracePath(
  points: readonly TracePoint[],
  spanMs: number,
  range: ValueRange,
  h: number
): string {
  let pen = 'M'
  const steps: string[] = []
  for (const point of points) {
    if (point === null) {
      pen = 'M'
      continue
    }
    const x = fraction(point[0], spanMs) * TRACK_UNITS
    steps.push(`${pen}${x.toFixed(1)} ${yOf(point[1], range, h).toFixed(1)}`)
    pen = 'L'
  }
  return steps.join(' ')
}

/** A bucket's mid value at the bucket's middle; an empty bucket is a break. */
function overviewPoints(row: RunOverviewRow, bucketMs: number): TracePoint[] {
  return row.lo.map((lo, i) => {
    const hi = row.hi[i]
    if (lo === null || hi === null || hi === undefined) return null
    return [(i + 0.5) * bucketMs, (lo + hi) / 2] as const
  })
}

function overviewPath(row: RunOverviewRow, bucketMs: number, spanMs: number, h: number): string {
  return tracePath(overviewPoints(row, bucketMs), spanMs, { lo: row.min, hi: row.max }, h)
}

type WindowSeries = RunSignalWindow['series'][number]

/**
 * How far a read's times sit from `started_at`: its `t_ms` count from its `t0` when it has one
 * (the run's earliest sample, never later than `started_at`), so the offset is 0 or negative.
 */
function windowOffsetMs(read: RunSignalWindow, startedAt: string): number {
  if (read.t0 === null) return 0
  const offset = Date.parse(read.t0) - Date.parse(startedAt)
  return Number.isFinite(offset) ? offset : 0
}

/** A series on the `started_at` axis: shifted by `offset`, its buckets from before it left out. */
function onSessionAxis(series: WindowSeries, offset: number): WindowSeries {
  if (offset === 0) return series
  const kept = series.t_ms.flatMap((t, i) => (t + offset >= 0 ? [i] : []))
  return {
    ...series,
    t_ms: kept.map((i) => series.t_ms[i] + offset),
    lo: kept.map((i) => series.lo[i]),
    hi: kept.map((i) => series.hi[i])
  }
}

/** A read's band (lo forward, hi back, closed) and its mid line. */
function windowPaths(series: WindowSeries, spanMs: number, h: number): string[] {
  const range = { lo: Math.min(...series.lo), hi: Math.max(...series.hi) }
  const at = (values: readonly number[]): TracePoint[] =>
    series.t_ms.map((t, i) => [t, values[i]] as const)
  const mid = series.t_ms.map((t, i) => [t, (series.lo[i] + series.hi[i]) / 2] as const)
  const band = [...at(series.lo), ...at(series.hi).reverse()]
  return [`${tracePath(band, spanMs, range, h)} Z`, tracePath(mid, spanMs, range, h)]
}

interface TraceProps {
  name: 'overview' | 'window' | 'summary'
  paths: readonly string[]
  h: number
  /** Paths drawn as a filled band: every other one, from the first, when set. */
  banded?: boolean
}

function Trace({ name, paths, h, banded = false }: TraceProps): JSX.Element {
  return (
    <svg
      className="recorded-timeline__trace"
      data-trace={name}
      viewBox={`0 0 ${TRACK_UNITS} ${h}`}
      preserveAspectRatio="none"
      style={{ height: h }}
      aria-hidden="true"
    >
      {paths.map((d, i) => (
        <path
          key={i}
          d={d}
          className={banded && i % 2 === 0 ? 'recorded-timeline__band' : 'recorded-timeline__line'}
          vectorEffect="non-scaling-stroke"
        />
      ))}
    </svg>
  )
}

interface RowTraceProps {
  row: RecordedRow
  open: boolean
  read: RunSignalWindow | undefined
  startedAt: string
  bucketMs: number
  spanMs: number
}

function RowTrace({ row, open, read, startedAt, bucketMs, spanMs }: RowTraceProps): JSX.Element {
  if (!open) {
    const first = row.signals.slice(0, 1).map((s) => overviewPath(s, bucketMs, spanMs, ROW_H))
    return <Trace name="overview" paths={first} h={ROW_H} />
  }
  if (!read) {
    const all = row.signals.map((s) => overviewPath(s, bucketMs, spanMs, OPEN_ROW_H))
    return <Trace name="overview" paths={all} h={OPEN_ROW_H} />
  }
  const offset = windowOffsetMs(read, startedAt)
  const drawn = read.series.map((s) => onSessionAxis(s, offset)).filter((s) => s.t_ms.length > 0)
  const paths = drawn.flatMap((s) => windowPaths(s, spanMs, OPEN_ROW_H))
  return <Trace name="window" paths={paths} h={OPEN_ROW_H} banded />
}

/** The points a window read asks: the track's pixel width, at most 2,000. */
function trackPoints(track: RefObject<HTMLDivElement | null>): number {
  const width = track.current?.getBoundingClientRect().width ?? 0
  return width > 0 ? Math.min(MAX_POINTS, Math.max(1, Math.round(width))) : DEFAULT_POINTS
}

interface RowLabelProps {
  row: RecordedRow
  open: boolean
  onOpen: (partId: string) => void
  onClose: (partId: string) => void
}

function RowLabel({ row, open, onOpen, onClose }: RowLabelProps): JSX.Element {
  const { partId } = row
  if (partId === null) return <span className="recorded-timeline__label">{row.name}</span>
  return (
    <button
      type="button"
      className="recorded-timeline__label"
      aria-expanded={open}
      onClick={() => (open ? onClose(partId) : onOpen(partId))}
    >
      {row.name}
    </button>
  )
}

interface TimelineRowProps extends Omit<RowLabelProps, 'open'> {
  open: boolean
  read: RunSignalWindow | undefined
  tags: readonly RecordedTimelineTag[]
  startedAt: string
  bucketMs: number
  spanMs: number
  onJump: (findingId: string) => void
  video?: RecordedTimelineVideo
  /** The session has several camera rows: a video gap is the run's, not this row's camera's. */
  camerasShared: boolean
}

/** A camera row's own video segments, in time order. */
const cameraSensors = (sensors: readonly SensorReference[], deviceId: string): SensorReference[] =>
  sensors
    .filter((s) => s.kind === 'camera' && s.device_id === deviceId && s.segment != null)
    .sort((a, b) => Date.parse(a.segment?.from_at ?? '') - Date.parse(b.segment?.from_at ?? ''))

interface CameraTrackProps extends Omit<TimelineRowProps, 'tags' | 'onOpen' | 'onClose'> {
  video: RecordedTimelineVideo
  /** The first occurrences of the row's findings. */
  ranges: readonly RecordedTimelineTag[]
}

/**
 * RV2, RV4: the frame strip, the run's video gaps on it, and the measures under it when open. A
 * gap names no camera: with several camera rows, each says the gap is on one of the cameras.
 */
function CameraTrack(props: CameraTrackProps): JSX.Element {
  const { row, video, ranges, spanMs } = props
  const { videoGap, videoGapShared } = BENCH_COPY.session
  const gapTitle = props.camerasShared ? videoGapShared : videoGap
  return (
    <>
      {video.gaps.map((g) => (
        <span
          key={`${g.fromMs}-${g.toMs}`}
          className="recorded-timeline__video-gap"
          data-video-gap=""
          title={gapTitle(g.count)}
          style={{ left: pct(g.fromMs, spanMs), width: widthPct(g.fromMs, g.toMs, spanMs) }}
        />
      ))}
      <RecordedFrameStrip
        projectId={video.projectId}
        runId={video.runId}
        startedAt={props.startedAt}
        spanMs={spanMs}
        sensors={cameraSensors(video.sensors, row.deviceId)}
        tags={ranges}
        onJump={props.onJump}
      />
      {props.open && (
        <RowTrace
          row={row}
          open
          read={props.read}
          startedAt={props.startedAt}
          bucketMs={props.bucketMs}
          spanMs={spanMs}
        />
      )}
    </>
  )
}

function TimelineRow({ row, tags, spanMs, ...rest }: TimelineRowProps): JSX.Element {
  const ranges = tags.filter((t) => row.findingIds.includes(t.findingId))
  const video = row.kind === 'camera' ? rest.video : undefined
  return (
    <div
      className="recorded-timeline__row"
      data-row={row.key}
      data-open={rest.open ? '' : undefined}
    >
      <RowLabel row={row} open={rest.open} onOpen={rest.onOpen} onClose={rest.onClose} />
      <div className="recorded-timeline__track">
        {ranges.map((t) => (
          <span
            key={t.findingId}
            className="recorded-timeline__finding"
            data-finding-range=""
            style={{ left: pct(t.fromMs, spanMs), width: widthPct(t.fromMs, t.toMs, spanMs) }}
          />
        ))}
        {video ? (
          <CameraTrack {...rest} row={row} spanMs={spanMs} video={video} ranges={ranges} />
        ) : (
          <RowTrace
            row={row}
            open={rest.open}
            read={rest.read}
            startedAt={rest.startedAt}
            bucketMs={rest.bucketMs}
            spanMs={spanMs}
          />
        )}
      </div>
    </div>
  )
}

interface AxisProps {
  spanMs: number
  playheadMs: number
  tags: readonly RecordedTimelineTag[]
  gaps: readonly RecordedTimelineGap[]
  track: RefObject<HTMLDivElement | null>
  onJump: (findingId: string) => void
}

function Axis({ spanMs, playheadMs, tags, gaps, track, onJump }: AxisProps): JSX.Element {
  return (
    <div className="recorded-timeline__axis">
      <span className="recorded-timeline__label" aria-hidden="true" />
      <div className="recorded-timeline__track" ref={track}>
        {sessionTicks(spanMs).map((t) => (
          <span
            key={t}
            className="recorded-timeline__tick"
            data-tick=""
            style={{ left: pct(t, spanMs) }}
          >
            {formatSessionClock(t)}
          </span>
        ))}
        {gaps.map((g) => (
          <span
            key={`${g.fromMs}-${g.toMs}`}
            className="recorded-timeline__gap"
            data-gap=""
            title={BENCH_COPY.session.gap(g.count)}
            style={{ left: pct(g.fromMs, spanMs), width: widthPct(g.fromMs, g.toMs, spanMs) }}
          />
        ))}
        {tags.map((t) => (
          <span
            key={t.findingId}
            className="recorded-timeline__tag"
            data-tag-at=""
            style={{ left: pct(t.fromMs, spanMs) }}
          >
            <FindingTag findingId={t.findingId} onJump={onJump} />
          </span>
        ))}
        <span
          className="recorded-timeline__playhead"
          data-playhead=""
          style={{ left: pct(playheadMs, spanMs) }}
        >
          <span className="recorded-timeline__playhead-time">{formatSessionClock(playheadMs)}</span>
        </span>
      </div>
    </div>
  )
}

interface GroupProps {
  group: RecordedGroup
  open: boolean
  header: boolean
  onToggle: (key: string) => void
  rowProps: (row: RecordedRow) => TimelineRowProps
  bucketMs: number
  spanMs: number
}

function TimelineGroup({
  group,
  open,
  header,
  onToggle,
  rowProps,
  bucketMs,
  spanMs
}: GroupProps): JSX.Element {
  const shown = open || !header
  const summary = group.rows.flatMap((r) =>
    r.signals.slice(0, 1).map((s) => overviewPath(s, bucketMs, spanMs, ROW_H))
  )
  return (
    <div className="recorded-timeline__group" data-group={group.key}>
      {header && (
        <div className="recorded-timeline__row recorded-timeline__row--group">
          <button
            type="button"
            className="recorded-timeline__label recorded-timeline__group-label"
            aria-expanded={open}
            onClick={() => onToggle(group.key)}
          >
            {group.label}
          </button>
          <div className="recorded-timeline__track">
            {!open && <Trace name="summary" paths={summary} h={ROW_H} />}
          </div>
        </div>
      )}
      {shown && group.rows.map((row) => <TimelineRow key={row.key} {...rowProps(row)} />)}
    </div>
  )
}

/** The timeline of one recorded session. */
export function RecordedTimeline(props: RecordedTimelineProps): JSX.Element {
  const { rows, spanMs, bucketMs, tags, openRows, windows } = props
  const track = useRef<HTMLDivElement | null>(null)
  const [toggled, setToggled] = useState<ReadonlyMap<string, boolean>>(new Map())
  const header = rows.reduce((n, g) => n + g.rows.length, 0) > 1
  const cameraRows = rows.flatMap((g) => g.rows).filter((row) => row.kind === 'camera').length
  const isOpen = (g: RecordedGroup): boolean => toggled.get(g.key) ?? g.open
  const toggle = (key: string): void => {
    const group = rows.find((g) => g.key === key)
    if (group) setToggled((prev) => new Map(prev).set(key, !isOpen(group)))
  }
  const rowProps = (row: RecordedRow): TimelineRowProps => ({
    row,
    open: row.partId !== null && openRows.has(row.partId),
    read: row.partId === null ? undefined : windows.get(row.partId),
    tags,
    startedAt: props.startedAt,
    bucketMs,
    spanMs,
    onOpen: (partId) => props.onOpenRow(partId, trackPoints(track)),
    onClose: props.onCloseRow,
    onJump: props.onJump,
    video: props.video,
    camerasShared: cameraRows > 1
  })
  return (
    <section className="recorded-timeline" aria-label={BENCH_COPY.session.timeline}>
      <header className="recorded-timeline__head">
        <h3 className="recorded-timeline__title">{BENCH_COPY.session.timeline}</h3>
        <span className="recorded-timeline__sub">{BENCH_COPY.session.timelineSub}</span>
      </header>
      <Axis
        spanMs={spanMs}
        playheadMs={props.playheadMs}
        tags={tags}
        gaps={props.gaps}
        track={track}
        onJump={props.onJump}
      />
      {rows.map((group) => (
        <TimelineGroup
          key={group.key}
          group={group}
          open={isOpen(group)}
          header={header}
          onToggle={toggle}
          rowProps={rowProps}
          bucketMs={bucketMs}
          spanMs={spanMs}
        />
      ))}
      <p className="recorded-timeline__hint">{BENCH_COPY.session.hint}</p>
    </section>
  )
}
