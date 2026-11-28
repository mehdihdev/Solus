/**
 * The session view's model (spec 1.15; live-bench.md §11a). Pure: a run detail in, the timeline's
 * rows, clock, ticks and session line out. Rows are built from the visible manifest's overview and
 * `sensors` (a run with no overview: from its parts and its sample); every time counts from
 * `summary.started_at` (V1), and `originLeadMs` maps it onto a window read's own origin. Words come from `BENCH_COPY.session`
 * except the unit and day words of the session line, which, like the sessions bar's chips
 * (`sessionsbar/benchSessionChips.ts`), are formatted here.
 */
import { BENCH_COPY } from '../benchCopy.constants'
import type { RunDetail, RunOverviewRow } from '../runs/runsApi'

export type RecordedRowKind = 'actuator' | 'imu' | 'scalar' | 'camera' | 'lidar' | 'raw'

export interface RecordedRow {
  key: string
  /** Null for a raw row: a device with overview rows and no part. */
  partId: string | null
  name: string
  kind: RecordedRowKind
  deviceId: string
  signals: RunOverviewRow[]
  findingIds: string[]
}

export interface RecordedGroup {
  key: string
  label: string
  rows: RecordedRow[]
  /** Whether the group starts open: it holds a finding, or the session has one row. */
  open: boolean
}

const IMU_WORDS = new Set(['roll', 'pitch', 'yaw', 'quaternion', 'orientation', 'accel', 'gyro'])
const ACTUATOR_WORDS = new Set(['position', 'current', 'velocity', 'torque', 'commanded', 'load'])
/** The group of parts with no sub-assembly, as the bench's actuator tabs name it. */
const OTHER_GROUP = 'Other'
const UNMAPPED_KEY = 'group:unmapped'

const MS_PER_TENTH = 100
const MS_PER_SECOND = 1000
const SECONDS_PER_MINUTE = 60
const MINUTES_PER_HOUR = 60
const MS_PER_MINUTE = SECONDS_PER_MINUTE * MS_PER_SECOND
const MS_PER_HOUR = MINUTES_PER_HOUR * MS_PER_MINUTE
const MAX_TICKS = 12
/** The buckets a run with no overview folds its sample into. */
const SAMPLE_BUCKETS = 200
const TICK_STEPS_MIN = [1, 2, 5, 10, 15, 30, 60]
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** The words of a signal's last segment: `elbow.commanded_angle` gives `commanded`, `angle`. */
const lastWords = (signal: string): string[] =>
  signal
    .slice(signal.lastIndexOf('.') + 1)
    .toLowerCase()
    .split('_')

const anyWordIn = (signals: readonly string[], words: ReadonlySet<string>): boolean =>
  signals.some((s) => lastWords(s).some((w) => words.has(w)))

/** A row's kind from its signal names alone: never a camera or a lidar. */
export function rowKindOf(signals: readonly string[]): 'actuator' | 'imu' | 'scalar' {
  if (anyWordIn(signals, IMU_WORDS)) return 'imu'
  if (anyWordIn(signals, ACTUATOR_WORDS)) return 'actuator'
  return 'scalar'
}

const plural = (n: number, one: string, many: string): string => `${n} ${n === 1 ? one : many}`
const partNoun = (n: number): string => (n === 1 ? 'part' : 'parts')

const hasOverview = (detail: RunDetail): boolean => (detail.manifest.overview ?? []).length > 0

/**
 * How many ms the run's window origin lies before `started_at` (bench-runs.md, "Reading a run's
 * signals"): the earliest of `started_at` and every sample packet's time and, for a run with
 * full-rate segments, every overview row's `first_at`. A window read's `from_ms`/`to_ms` count from
 * that origin, so a time on the session's axis is asked as that time plus this lead.
 */
export function originLeadMs(detail: RunDetail): number {
  const { manifest } = detail
  const started = Date.parse(manifest.started_at)
  const firsts = (manifest.segments ?? []).length > 0 ? (manifest.overview ?? []) : []
  const times = [
    ...manifest.packets.map((p) => Date.parse(p.timestamp)),
    ...firsts.map((row) => Date.parse(row.first_at))
  ]
  const earliest = times.reduce((min, t) => (t < min ? t : min), started)
  return Number.isFinite(earliest) ? Math.max(0, Math.round(started - earliest)) : 0
}

/**
 * The span a run with no overview folds its sample over, in ms from `started_at`: the run's own
 * (`ended_at`), so one packet stamped past it (a board with an unset clock) cannot collapse the
 * buckets; the latest packet only while the run has no end.
 */
function sampleSpanMs(detail: RunDetail): number {
  const started = Date.parse(detail.summary.started_at)
  const { ended_at } = detail.summary
  const ended = ended_at === null ? Number.NaN : Date.parse(ended_at) - started
  if (Number.isFinite(ended) && ended > 0) return ended
  return detail.manifest.packets.reduce(
    (latest, p) => Math.max(latest, Date.parse(p.timestamp) - started),
    0
  )
}

/** The overview's bucket width; for a run with no overview, the sample's (its span in 200). */
export function recordedBucketMs(detail: RunDetail): number {
  if (hasOverview(detail)) return detail.manifest.overview_bucket_ms ?? 0
  const end = sampleSpanMs(detail)
  return Number.isFinite(end) ? Math.max(1, Math.ceil(end / SAMPLE_BUCKETS)) : 1
}

/** The first and last time and the range of some samples. */
interface SampleExtent {
  first: number
  last: number
  min: number
  max: number
}

/**
 * One sampled signal folded as it is read: its count, the extent of its drawn samples and of
 * those outside the span, and its buckets.
 */
interface SampleFold {
  unit: string | null
  count: number
  drawn: SampleExtent
  outside: SampleExtent
  lo: Array<number | null>
  hi: Array<number | null>
}

const emptyExtent = (): SampleExtent => ({
  first: Number.POSITIVE_INFINITY,
  last: Number.NEGATIVE_INFINITY,
  min: Number.POSITIVE_INFINITY,
  max: Number.NEGATIVE_INFINITY
})

const emptyFold = (unit: string | null): SampleFold => ({
  unit,
  count: 0,
  drawn: emptyExtent(),
  outside: emptyExtent(),
  lo: Array.from({ length: SAMPLE_BUCKETS }, () => null),
  hi: Array.from({ length: SAMPLE_BUCKETS }, () => null)
})

/** Widens an extent this module made and owns by one sample. */
function widen(extent: SampleExtent, at: number, v: number): void {
  extent.first = Math.min(extent.first, at)
  extent.last = Math.max(extent.last, at)
  extent.min = Math.min(extent.min, v)
  extent.max = Math.max(extent.max, v)
}

/** Adds one sample to a fold this module made and owns (never a manifest's own data). */
function addSample(fold: SampleFold, at: number, v: number, bucket: number): void {
  fold.count += 1
  if (bucket < 0) {
    widen(fold.outside, at, v)
    return
  }
  widen(fold.drawn, at, v)
  const b = Math.min(SAMPLE_BUCKETS - 1, bucket)
  fold.lo[b] = Math.min(fold.lo[b] ?? v, v)
  fold.hi[b] = Math.max(fold.hi[b] ?? v, v)
}

/** How far past the span's end a packet is still drawn (the server's `OVERVIEW_AHEAD_SLACK`). */
const AHEAD_SLACK_MS = 60 * MS_PER_SECOND

/**
 * Every (device, signal) of the sample's packets, in packet order, folded in one pass, placed as
 * the server's overview places them (bench-runs.md O1, O5): a packet before `started_at` in the
 * first bucket, one up to 60 s past the span's end in the last. A packet later than that counts in
 * the row's count only: its times and range are the drawn samples', so one glitch cannot flatten
 * the trace.
 */
function sampleFolds(detail: RunDetail, bucketMs: number): Map<string, Map<string, SampleFold>> {
  const origin = Date.parse(detail.summary.started_at)
  const spanMs = sampleSpanMs(detail)
  const folds = new Map<string, Map<string, SampleFold>>()
  for (const packet of detail.manifest.packets) {
    const at = Date.parse(packet.timestamp)
    if (!Number.isFinite(at)) continue
    const device = folds.get(packet.device_id) ?? new Map<string, SampleFold>()
    folds.set(packet.device_id, device)
    const rel = at - origin
    const bucket = rel > spanMs + AHEAD_SLACK_MS ? -1 : Math.max(0, Math.floor(rel / bucketMs))
    for (const [signal, value] of Object.entries(packet.values)) {
      if (!Number.isFinite(value)) continue
      const fold = device.get(signal) ?? emptyFold(packet.units[signal] ?? null)
      device.set(signal, fold)
      addSample(fold, at, value, bucket)
    }
  }
  return folds
}

/** A fold as an overview row; one with no drawn sample shows its others (nothing else to show). */
function sampleRow(deviceId: string, signal: string, fold: SampleFold): RunOverviewRow {
  const shown = Number.isFinite(fold.drawn.first) ? fold.drawn : fold.outside
  return {
    device_id: deviceId,
    signal,
    unit: fold.unit,
    count: fold.count,
    first_at: new Date(shown.first).toISOString(),
    last_at: new Date(shown.last).toISOString(),
    min: shown.min,
    max: shown.max,
    lo: fold.lo,
    hi: fold.hi
  }
}

/**
 * The rows the timeline draws: the overview's, else (a sim run, a run from before P4, an import)
 * the sample's packets folded into the same shape, from `started_at`, on `recordedBucketMs`.
 */
export function recordedOverview(detail: RunDetail): RunOverviewRow[] {
  if (hasOverview(detail)) return detail.manifest.overview ?? []
  const folds = sampleFolds(detail, recordedBucketMs(detail))
  return [...folds].flatMap(([deviceId, signals]) =>
    [...signals].map(([signal, fold]) => sampleRow(deviceId, signal, fold))
  )
}

function overviewByDevice(detail: RunDetail): Map<string, RunOverviewRow[]> {
  const byDevice = new Map<string, RunOverviewRow[]>()
  for (const row of recordedOverview(detail))
    byDevice.set(row.device_id, [...(byDevice.get(row.device_id) ?? []), row])
  return byDevice
}

const findingsOf = (detail: RunDetail, id: string): string[] =>
  (detail.manifest.findings ?? []).filter((f) => f.subjects.includes(id)).map((f) => f.finding_id)

function partRows(
  detail: RunDetail,
  overview: ReadonlyMap<string, RunOverviewRow[]>
): RecordedRow[] {
  const sensorKind = new Map(detail.manifest.sensors.map((s) => [s.device_id, s.kind]))
  // A run with no overview draws every part, with its sample's trace when the sample holds one.
  const everyPart = !hasOverview(detail)
  const seen = new Set<string>()
  return detail.manifest.parts.flatMap((part) => {
    // RV3: a camera with recorded video has its row though it has no overview row.
    const shown = everyPart || sensorKind.get(part.device_id) === 'camera'
    const signals = overview.get(part.device_id) ?? (shown ? [] : undefined)
    if (!signals || seen.has(part.entity_id)) return []
    seen.add(part.entity_id)
    const kind = sensorKind.get(part.device_id) ?? rowKindOf(signals.map((s) => s.signal))
    const key = `part:${part.entity_id}`
    const findingIds = findingsOf(detail, part.entity_id)
    return [
      {
        key,
        partId: part.entity_id,
        name: part.name,
        kind,
        deviceId: part.device_id,
        signals,
        findingIds
      }
    ]
  })
}

function rawRows(
  detail: RunDetail,
  overview: ReadonlyMap<string, RunOverviewRow[]>
): RecordedRow[] {
  const mapped = new Set(detail.manifest.parts.map((p) => p.device_id))
  return [...overview.entries()]
    .filter(([deviceId]) => !mapped.has(deviceId))
    .map(([deviceId, signals]) => ({
      key: `device:${deviceId}`,
      partId: null,
      name: deviceId,
      kind: 'raw' as const,
      deviceId,
      signals,
      findingIds: findingsOf(detail, deviceId)
    }))
}

const hasFinding = (rows: readonly RecordedRow[]): boolean =>
  rows.some((r) => r.findingIds.length > 0)

function partGroups(
  rows: readonly RecordedRow[],
  groupOf: (partId: string) => string | null
): RecordedGroup[] {
  const byName = new Map<string | null, RecordedRow[]>()
  for (const row of rows) {
    const name = row.partId === null ? null : groupOf(row.partId)
    byName.set(name, [...(byName.get(name) ?? []), row])
  }
  const named = [...byName.entries()].filter(([name]) => name !== null)
  const other = byName.get(null)
  const ordered: Array<[string, RecordedRow[]]> = [
    ...(named as Array<[string, RecordedRow[]]>),
    ...(other ? [[OTHER_GROUP, other] as [string, RecordedRow[]]] : [])
  ]
  return ordered.map(([name, grouped]) => ({
    key: `group:${name}`,
    label: BENCH_COPY.session.group(name, grouped.length, partNoun(grouped.length)),
    rows: grouped,
    open: hasFinding(grouped)
  }))
}

/**
 * The timeline's rows: a part row a visible manifest part with overview rows (every part when the
 * run has no overview: its rows are then the sample's, `recordedOverview`), a raw row a device
 * with overview rows and no part (in `Not mapped to a part`), grouped by `groupOf` (the part view's
 * sub-assembly name; parts with none last, as `Other`). A group with a finding starts open; a
 * session of one row is one open group, which the timeline draws without a header.
 */
export function buildRecordedRows(
  detail: RunDetail,
  groupOf: (partId: string) => string | null
): RecordedGroup[] {
  const overview = overviewByDevice(detail)
  const parts = partRows(detail, overview)
  const raw = rawRows(detail, overview)
  const unmapped: RecordedGroup[] =
    raw.length === 0
      ? []
      : [
          {
            key: UNMAPPED_KEY,
            label: BENCH_COPY.session.unmapped,
            rows: raw,
            open: hasFinding(raw)
          }
        ]
  const groups = [...partGroups(parts, groupOf), ...unmapped]
  const total = parts.length + raw.length
  return total === 1 ? groups.map((g) => ({ ...g, open: true })) : groups
}

const pad2 = (n: number): string => String(n).padStart(2, '0')

/** `02:14.3`; `1:02:14.3` from an hour. A negative or bad time reads `00:00.0`. */
export function formatSessionClock(ms: number): string {
  const tenths = Number.isFinite(ms) && ms > 0 ? Math.floor(ms / MS_PER_TENTH) : 0
  const seconds = Math.floor(tenths / 10)
  const h = Math.floor(seconds / (SECONDS_PER_MINUTE * MINUTES_PER_HOUR))
  const m = Math.floor(seconds / SECONDS_PER_MINUTE) % MINUTES_PER_HOUR
  const mmss = `${pad2(m)}:${pad2(seconds % SECONDS_PER_MINUTE)}.${tenths % 10}`
  return h > 0 ? `${h}:${mmss}` : mmss
}

function tickStep(spanMs: number): number {
  const fits = TICK_STEPS_MIN.map((m) => m * MS_PER_MINUTE).find(
    (step) => Math.floor(spanMs / step) < MAX_TICKS
  )
  return fits ?? Math.ceil(spanMs / (MAX_TICKS - 1) / MS_PER_HOUR) * MS_PER_HOUR
}

/** The axis ticks from 0: every minute; 2, 5, 10, 15, 30 or 60 minutes so at most 12. */
export function sessionTicks(spanMs: number): number[] {
  if (!Number.isFinite(spanMs) || spanMs < 0) return []
  const step = tickStep(spanMs)
  return Array.from({ length: Math.floor(spanMs / step) + 1 }, (_, i) => i * step)
}

const startOfDay = (at: Date, daysBack = 0): number =>
  new Date(at.getFullYear(), at.getMonth(), at.getDate() - daysBack).getTime()

/** `today 14:05`, `yesterday 14:05`, `12 Nov 14:05`, in local time. */
function whenWords(startedMs: number, now: Date): string {
  const at = new Date(startedMs)
  const time = `${pad2(at.getHours())}:${pad2(at.getMinutes())}`
  if (startedMs >= startOfDay(now)) return `today ${time}`
  if (startedMs >= startOfDay(now, 1)) return `yesterday ${time}`
  return `${at.getDate()} ${MONTHS[at.getMonth()]} ${time}`
}

/** `42 s`, `3 min 42 s`, `1 h 3 min`; rounded up to the whole second, as the sessions bar is.
 *  Every place that words a recorded length reads it from here (This recording too). */
export function durationWords(ms: number): string {
  const s = Math.ceil(Math.max(0, ms) / MS_PER_SECOND)
  const min = Math.floor(s / SECONDS_PER_MINUTE)
  if (min === 0) return `${s} s`
  if (min < MINUTES_PER_HOUR) return `${min} min ${s % SECONDS_PER_MINUTE} s`
  return `${Math.floor(min / MINUTES_PER_HOUR)} h ${min % MINUTES_PER_HOUR} min`
}

/** `Session · today 14:05 · 3 min 42 s · 14 parts`; a running session counts up to `now`. */
export function sessionLine(detail: RunDetail, now: Date): string {
  const { started_at, ended_at } = detail.summary
  const started = Date.parse(started_at)
  const ended = ended_at === null ? now.getTime() : Date.parse(ended_at)
  const parts = new Set(detail.manifest.parts.map((p) => p.entity_id)).size
  return BENCH_COPY.session.line(
    whenWords(started, now),
    durationWords(ended - started),
    plural(parts, 'part', 'parts')
  )
}
