import { decodeModelCalls } from '../data/benchLooks'
import { withinCodePoints } from '../data/benchText'
import { robotPullCheck } from '../robotlink/robotLinkWire'
import type {
  RunComparison,
  RunDetail,
  RunFindings,
  RunSignalWindow,
  RunSummary,
  RunWriteUp
} from './runsApi'
type Check = (value: unknown) => boolean
const object = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
/** `min` to `max` code points, as the server counts (an emoji is one). */
const text =
  (max: number, min = 1): Check =>
  (value) =>
    withinCodePoints(value, max, min)
const finite: Check = (value) => typeof value === 'number' && Number.isFinite(value)
const count =
  (max = Number.MAX_SAFE_INTEGER): Check =>
  (value) =>
    typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && value <= max
const nullable =
  (check: Check): Check =>
  (value) =>
    value === null || check(value)
const optional =
  (check: Check): Check =>
  (value) =>
    value === undefined || check(value)
const oneOf =
  (...items: unknown[]): Check =>
  (value) =>
    items.includes(value)
const uuid: Check = (value) =>
  typeof value === 'string' && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value)
const array =
  (max: number, check: Check): Check =>
  (value) =>
    Array.isArray(value) && value.length <= max && value.every(check)
function shape(fields: Record<string, Check>): Check {
  return (value) =>
    object(value) &&
    Object.keys(value).every((key) => Object.hasOwn(fields, key)) &&
    Object.entries(fields).every(([key, check]) => check(value[key]))
}
function validDate(year: number, month: number, day: number): boolean {
  const days = new Date(Date.UTC(year, month, 0)).getUTCDate()
  return year > 0 && month >= 1 && month <= 12 && day >= 1 && day <= days
}
function characterBytes(character: string): number {
  const point = character.codePointAt(0) ?? 0
  if (point < 32 || (point >= 0xd800 && point <= 0xdfff)) return 6
  if (character === '"' || character === '\\') return 2
  if (point < 128) return 1
  if (point < 2048) return 2
  return point < 65536 ? 3 : 4
}
const timestamp: Check = (value) => {
  if (typeof value !== 'string' || value.length > 40) return false
  const match =
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|[+-](\d{2}):(\d{2}))$/.exec(
      value
    )
  if (!match) return false
  const [, year, month, day, hour, minute, second, zoneHour = '0', zoneMinute = '0'] = match
  return (
    validDate(Number(year), Number(month), Number(day)) &&
    validClock(Number(hour), Number(minute), Number(second)) &&
    validClock(Number(zoneHour), Number(zoneMinute), 0) &&
    Number.isFinite(Date.parse(value))
  )
}
/** What a run is of (docs/api/bench-runs.md, SOLUSDEV-330 P1); absent on a pre-P1 response. */
const runSubject = shape({
  kind: oneOf('robot', 'part', 'parts', 'recording'),
  root_id: nullable(uuid),
  part_ids: array(256, uuid),
  source: oneOf('live', 'sim_session', 'recording')
})
const sha256: Check = (v) => typeof v === 'string' && /^[0-9a-f]{64}$/.test(v)
/** A JSON object of at most `max` keys, as the server bounds its free-form maps. */
const boundedObject =
  (max: number): Check =>
  (v) =>
    object(v) && Object.keys(v).length <= max
const simInfo = shape({
  provider: text(512),
  family: optional(nullable(text(512))),
  version: optional(nullable(text(512))),
  model_sha256: optional(nullable(sha256)),
  scene_ref: optional(nullable(text(512))),
  routine: optional(boundedObject(64))
})
/** The hardware routine a run was filed under (SOLUSDEV-326 P8; docs/api/bench-runs.md,
 *  "manifest.routine"; the server's `RoutineRecord`). `args` and `bounds` are the approved
 *  request as stored: bounded by their key counts here; the bench reads neither today. */
const routineRecord = shape({
  kind: oneOf('jog', 'sweep', 'joint_trajectory'),
  args: boundedObject(64),
  bounds: boundedObject(8),
  torque_limit_fraction: (v) => finite(v) && (v as number) > 0 && (v as number) <= 1,
  approver_id: uuid,
  confirmation_id: text(128),
  from_sim_run: optional(nullable(uuid)),
  end_reason: optional(nullable(text(64)))
})
const summaryCheck = shape({
  id: uuid,
  robot_id: nullable(uuid),
  subject: optional(nullable(runSubject)),
  session_ids: optional(array(4, uuid)),
  session_id: nullable(uuid),
  name: text(120),
  origin: oneOf('live', 'recorded', 'synthetic', 'sim'),
  status: oneOf('running', 'completed', 'truncated', 'interrupted'),
  started_at: timestamp,
  ended_at: nullable(timestamp),
  packet_count: count(10000),
  drop_count: count(),
  /** The packets the capture took (version 3); `packet_count` is the sample the manifest holds. */
  recorded_count: optional(nullable(count())),
  artifact_id: nullable(uuid),
  baseline: optional(oneOf(true, false)),
  pinned: optional(oneOf(true, false)),
  recording_mode: optional(nullable(oneOf('full', 'overview_only')))
})
const dictionary =
  (max: number, keyCheck: Check, valueCheck: Check, min = 0): Check =>
  (value) =>
    object(value) &&
    Object.keys(value).length >= min &&
    Object.keys(value).length <= max &&
    Object.entries(value).every(([key, item]) => keyCheck(key) && valueCheck(item))
const packetShape = shape({
  device_id: text(512),
  timestamp,
  values: dictionary(256, text(128), finite, 1),
  units: dictionary(256, text(128), text(32)),
  seq: optional(nullable(count())),
  schema_version: optional((value) => count(1000000)(value) && value !== 0),
  producer_at: optional(nullable(timestamp))
})
const safeInteger: Check = (value) => Number.isSafeInteger(value)
/** A wrap modulus is a power of two from 2^20 to 2^40 microseconds, as the server's model checks. */
const moduli = Array.from({ length: 21 }, (_, step) => 2 ** (20 + step))
/** `RunManifest.clocks` (manifest version 2): how a device's packets were placed on the run's axis. */
const clockSegment = shape({ from_seq: nullable(count()), offset_us: safeInteger })
const runClock = shape({
  source: text(256),
  device_id: text(512),
  basis: oneOf('wall', 'since_boot', 'recorded'),
  stamped_by: oneOf('host', 'device', 'unknown'),
  method: nullable(text(32)),
  offset_us: nullable(safeInteger),
  jitter_us: nullable(count()),
  modulus_us: nullable(oneOf(...moduli)),
  wraps: count(),
  resets: count(),
  segments: array(8, clockSegment)
})
const packet: Check = (value) =>
  packetShape(value) &&
  object(value) &&
  object(value.units) &&
  object(value.values) &&
  Object.keys(value.units).every((key) => Object.hasOwn(value.values as object, key))
const part = shape({
  entity_id: uuid,
  name: text(512),
  device_id: text(512),
  current_signal: optional(nullable(text(128))),
  position_signal: optional(nullable(text(128))),
  command_signal: optional(nullable(text(128))),
  stall_current_a: optional(nullable((value) => finite(value) && (value as number) > 0)),
  position_min: optional(nullable(finite)),
  position_max: optional(nullable(finite)),
  position_unit: optional(nullable(text(32, 0))),
  code_site: optional(nullable(text(512))),
  cad_revision: optional(nullable(text(512)))
})
const atLeastOne: Check = (value) => count()(value) && (value as number) >= 1
/** A video segment's width or height, as the server bounds it (1 to 4096). */
const pixels: Check = (value) => count(4096)(value) && (value as number) >= 1
const sensor = shape({
  artifact_id: uuid,
  timestamp,
  kind: oneOf('camera', 'lidar'),
  device_id: text(512),
  segment: optional(
    nullable(
      shape({
        from_at: timestamp,
        to_at: timestamp,
        codec: text(64),
        producer: text(128),
        width: optional(nullable(pixels)),
        height: optional(nullable(pixels)),
        frame_count: optional(nullable(atLeastOne))
      })
    )
  )
})
const snapshot = shape({
  entity_id: uuid,
  kind: text(512),
  name: text(512),
  source_id: optional(nullable(uuid)),
  revision: optional(nullable(text(512))),
  data: optional(nullable(text(65536, 0))),
  digest: optional(nullable(sha256))
})
const severity = oneOf('info', 'warning', 'critical')
const positive: Check = (value) => count(1e9)(value) && (value as number) >= 1
const flag = oneOf(true, false)
/** One event window of a finding, and one candidate cause (manifest version 3). */
const findingWindow = shape({ from_at: timestamp, to_at: timestamp, derived: flag })
const causeEvidence = array(4, text(240))
const findingCause = shape({
  kind: text(64),
  evidence_for: causeEvidence,
  evidence_against: causeEvidence
})
/** `RunManifest.findings` (SOLUSDEV-321 P2-T7): at most 64, each bounded as the server's model. */
const recordedFinding = shape({
  finding_id: uuid,
  rule_id: text(128),
  subjects: array(64, uuid),
  severity,
  count: positive,
  first_seen: timestamp,
  last_seen: timestamp,
  headline: optional(nullable(text(512))),
  occurrences: optional(array(16, findingWindow)),
  causes: optional(array(8, findingCause))
})
/** One (device, signal) of a run on the overview grid; `lo` and `hi` are as long as each other. */
const overviewShape = shape({
  device_id: text(512),
  signal: text(128),
  unit: nullable(text(32, 0)),
  count: atLeastOne,
  first_at: timestamp,
  last_at: timestamp,
  min: finite,
  max: finite,
  lo: array(512, nullable(finite)),
  hi: array(512, nullable(finite))
})
const overviewRow: Check = (value) =>
  overviewShape(value) &&
  object(value) &&
  (value.lo as unknown[]).length === (value.hi as unknown[]).length
const segmentRow = shape({
  artifact_id: uuid,
  index: count(1023),
  from_at: timestamp,
  to_at: timestamp,
  message_count: atLeastOne,
  bytes: (value) => count(32 * 1024 * 1024)(value) && (value as number) >= 1
})
const gapRow = shape({ from_at: timestamp, to_at: timestamp, count: atLeastOne })
const stopReason = nullable(oneOf('session_cap', 'segment_limit', 'writer_failed', 'interrupted'))
const recordingState = shape({
  mode: oneOf('full', 'overview_only'),
  segments: array(1024, segmentRow),
  gaps: array(64, gapRow),
  bytes: count(),
  written: count(),
  dropped: count(),
  stopped_at: nullable(timestamp),
  stop_reason: stopReason,
  overview_only_reason: nullable(oneOf('project_cap', 'spool_unavailable')),
  // P5 video: absent on a P4 detail
  sensor_bytes: optional(count()),
  sensor_dropped: optional(count()),
  sensor_gaps: optional(array(64, gapRow)),
  sensor_stopped_at: optional(nullable(timestamp)),
  sensor_stop_reason: optional(stopReason),
  // P10 (K15): the pull of the run's robot copy; absent or null for a run with none
  robot: optional(nullable(robotPullCheck))
})
const revisionShape = shape({
  what: oneOf('firmware_build', 'code_commit', 'working_copy', 'cad_revision', 'config_version'),
  subject_id: nullable(uuid),
  subject_name: nullable(text(160)),
  state: oneOf('recorded', 'unknown', 'not_applicable'),
  value: nullable(text(128)),
  label: nullable(text(160)),
  producer: nullable(text(64)),
  as_of: nullable(timestamp),
  reason: nullable(text(120))
})
/** As the server's model: recorded states a value, unknown states a reason, neither both. */
const revisionRow: Check = (value) => {
  if (!revisionShape(value) || !object(value)) return false
  const [hasValue, hasReason] = [value.value !== null, value.reason !== null]
  if (value.state === 'recorded') return hasValue && !hasReason
  return value.state === 'unknown' ? hasReason && !hasValue : !hasValue
}
const writeUpLine = shape({
  text: text(300),
  fact_ids: array(8, (value) => typeof value === 'string' && /^f[0-9]{1,3}$/.test(value)),
  part_ids: array(16, uuid),
  finding_id: nullable(uuid),
  from_ms: nullable(safeInteger),
  to_ms: nullable(safeInteger)
})
const writeUpBlocks = shape({
  what_happened: array(8, writeUpLine),
  findings: array(16, writeUpLine),
  comparison: nullable(array(4, writeUpLine)),
  what_changed: nullable(array(8, writeUpLine)),
  try_next: nullable(array(6, writeUpLine))
})
const writeUpCheck = shape({
  version: oneOf(1),
  state: oneOf('writing', 'written'),
  sol_mode: oneOf('guide', 'expert'),
  generated_at: timestamp,
  model_made: flag,
  plan_digest: sha256,
  compared_with: nullable(uuid),
  trimmed: flag,
  blocks: writeUpBlocks
})
const manifestShape = shape({
  schema_version: oneOf(1, 2, 3),
  robot_id: nullable(uuid),
  subject: optional(nullable(runSubject)),
  sim: optional(nullable(simInfo)),
  started_at: timestamp,
  packets: array(10000, packet),
  sensors: array(10000, sensor),
  parts: array(256, part),
  snapshots: array(256, snapshot),
  findings: optional(array(64, recordedFinding)),
  clocks: optional(array(64, runClock)),
  // version 3: what the run recorded at full rate and what stood on the robot when it began
  devices: optional(array(4096, text(512))),
  overview_bucket_ms: optional(count()),
  overview: optional(array(4096, overviewRow)),
  sample_cell_ms: optional(count(655360)),
  segments: optional(array(1024, segmentRow)),
  revisions: optional(array(512, revisionRow)),
  // only a run a hardware routine moved the robot for carries a record; else null or absent
  routine: optional(nullable(routineRecord))
})
const occurrence = nullable(shape({ finding_id: uuid, count: positive }))
const findingDelta = shape({
  rule_id: text(128),
  subjects: array(64, uuid),
  change: oneOf('new', 'cleared', 'persisting'),
  severity,
  baseline: occurrence,
  candidate: occurrence
})
const manifest: Check = (value) => {
  if (!bounded(value) || !manifestShape(value) || !object(value)) return false
  const parts = value.parts as Array<{ entity_id: string; device_id: string }>
  if (
    new Set(parts.map((row) => row.entity_id.toLowerCase())).size !== parts.length ||
    new Set(parts.map((row) => row.device_id)).size !== parts.length
  )
    return false
  const identities = new Set<string>()
  for (const row of value.packets as Array<{ device_id: string; values: object }>) {
    for (const key of Object.keys(row.values)) identities.add(JSON.stringify([row.device_id, key]))
    if (identities.size > 4096) return false
  }
  return true
}
/** The run's model calls per kind (P7-19): an object of whole counts; a kind this app does not
 * know is dropped after the check, not refused. */
const modelCallsCheck: Check = (value) =>
  object(value) && Object.keys(value).length <= 16 && Object.values(value).every(count())
const detailCheck: Check = (value) =>
  shape({
    summary: summaryCheck,
    manifest,
    recording: optional(nullable(recordingState)),
    write_up: optional(nullable(writeUpCheck)),
    model_calls: optional(nullable(modelCallsCheck))
  })(value) &&
  object(value) &&
  object(value.summary) &&
  object(value.manifest) &&
  value.summary.robot_id === value.manifest.robot_id
const scalar: Check = (value) => value === null || finite(value) || text(512, 0)(value)
const findingFields = {
  evidence_origin: optional(oneOf('live', 'recorded', 'synthetic', 'sim')),
  findings: array(
    256,
    shape({
      entity_id: uuid,
      headline: text(1024),
      explanation: text(2048),
      detail: text(2048),
      code_site: nullable(text(512)),
      cad_revision: nullable(text(512)),
      evidence: shape({
        stall_current_a: (value) => finite(value) && (value as number) > 0,
        measured_current_min_a: finite,
        commanded_min: finite,
        commanded_max: finite,
        configured_min: nullable(finite),
        configured_max: nullable(finite),
        position_unit: text(32),
        samples: (value) => count(10000)(value) && (value as number) >= 3,
        window_start: timestamp,
        window_end: timestamp
      })
    })
  ),
  insufficient: array(256, shape({ entity_id: nullable(uuid), reason: text(2048) }))
}
const findingsCheck = shape(findingFields)
const configChange: Check = (value) => {
  if (
    !shape({
      entity_id: uuid,
      field: oneOf('position_min', 'position_max', 'position_unit', 'code_site', 'cad_revision'),
      before: scalar,
      after: scalar
    })(value) ||
    !object(value)
  )
    return false
  const check =
    value.field === 'position_min' || value.field === 'position_max'
      ? nullable(finite)
      : nullable(
          text(value.field === 'position_unit' ? 32 : 512, value.field === 'position_unit' ? 0 : 1)
        )
  return check(value.before) && check(value.after)
}
/** A part's residual against the twin's motion (`analysis.residual_attribution`). */
const residualParameter = oneOf('mass', 'limit', 'sensor_offset', 'contact')
const residual = shape({
  status: oneOf('attributed', 'unattributed', 'consistent', 'insufficient'),
  parameter: nullable(residualParameter),
  reason: optional(text(2048)),
  explained: optional(dictionary(4, residualParameter, finite)),
  estimate: optional(
    dictionary(
      4,
      residualParameter,
      dictionary(2, text(16), (value) => finite(value) || text(16)(value))
    )
  ),
  residual_rms: optional(finite),
  samples: optional(count(256))
})
const passed = nullable(oneOf(true, false))
/** Compare's reading of a real run against its routine's twin (docs/api/bench-runs.md). */
const simControl = shape({
  sim_result_id: uuid,
  real_passed: passed,
  sim_passed: passed,
  task_passed: passed,
  sim_control: nullable(
    oneOf('electrical_or_mechanical', 'software', 'policy_or_perception', 'consistent')
  ),
  reason: nullable(text(2048)),
  simulation_gap: oneOf(true, false),
  residuals: dictionary(256, uuid, residual)
})
const comparisonCheck = shape({
  config_changes: array(1280, configChange),
  source_snapshots_changed: oneOf(true, false),
  divergences: array(
    8192,
    shape({
      device_id: text(512),
      signal: text(128),
      aligned_samples: count(10000),
      max_difference: (value) => finite(value) && (value as number) >= 0,
      unit: nullable(text(32))
    })
  ),
  clamp_attributions: array(
    256,
    shape({ entity_id: uuid, explanation: text(2048), before_limit: finite, after_limit: finite })
  ),
  insufficient: array(8192, shape({ device_id: text(512), signal: text(128), reason: text(2048) })),
  finding_deltas: optional(array(128, findingDelta)),
  expected_source: optional(oneOf('baseline_run', 'definition', 'sim')),
  evidence: optional(simControl)
})
/** Bound traversal and decoded text before nested validation. Never stringify an
 * unvalidated graph or allocate a second whole response to measure its size. */
class DecodeBudget {
  private bytes = 0
  private nodes = 0
  constructor(private readonly limit: number) {}
  visit(item: unknown, depth: number): boolean {
    if (++this.nodes > 4194304 || depth > 12 || this.bytes > this.limit) return false
    if (typeof item === 'string') return this.string(item)
    if (Array.isArray(item)) return this.array(item, depth)
    if (object(item)) return this.record(item, depth)
    if (item === null || typeof item === 'boolean' || finite(item))
      this.bytes += String(item).length
    else return false
    return this.bytes <= this.limit
  }
  private string(item: string): boolean {
    if (item.length > 65536) return false
    this.bytes += 2
    for (const character of item) this.bytes += characterBytes(character)
    return this.bytes <= this.limit
  }
  private array(item: unknown[], depth: number): boolean {
    if (item.length > 10000) return false
    this.bytes += item.length + 2
    return item.every((child) => this.visit(child, depth + 1)) && this.bytes <= this.limit
  }
  private record(item: Record<string, unknown>, depth: number): boolean {
    const entries = Object.entries(item)
    if (entries.length > 256) return false
    this.bytes += entries.length * 2 + 2
    return (
      entries.every(([key, child]) => this.visit(key, depth + 1) && this.visit(child, depth + 1)) &&
      this.bytes <= this.limit
    )
  }
}
function bounded(value: unknown, limit = 8 * 1024 * 1024): boolean {
  return new DecodeBudget(limit).visit(value, 0)
}
function decode<T>(value: unknown, check: Check, limit?: number): T {
  if (!bounded(value, limit) || !check(value))
    throw new Error('Invalid run response; recorded evidence could not be read safely.')
  return value as T
}
/** The robot or lone part a run is rooted at; null for a run of parts of several roots. Lives
 * here, beside the shapes, so a test that mocks `runsApi` keeps the real reading. */
export function runSubjectRoot(run: RunSummary): string | null {
  return run.subject?.root_id ?? run.robot_id
}
/** Whether POST /runs/compare takes the pair (docs/api/bench-runs.md): one non-null root, or at
 * least one recorded part in common. Mirrors the server, so the picker offers no 422. */
export function comparableRuns(a: RunSummary, b: RunSummary): boolean {
  const root = runSubjectRoot(a)
  if (root !== null && root === runSubjectRoot(b)) return true
  const parts = new Set(a.subject?.part_ids ?? [])
  return (b.subject?.part_ids ?? []).some((id) => parts.has(id))
}
export const decodeRunSummary = (value: unknown): RunSummary => decode(value, summaryCheck)
/** The manifest's own 8 MiB, and room for the recording state and the write-up beside it. */
const DETAIL_BYTES = 8 * 1024 * 1024 + 512 * 1024
/** The wire's `model_calls` becomes `modelCalls` (known kinds only); a detail that does not carry
 * the key is returned as it came. */
function withModelCalls(wire: RunDetail & { model_calls?: unknown }): RunDetail {
  if (wire.model_calls === undefined) return wire
  const { model_calls: calls, ...rest } = wire
  return { ...rest, modelCalls: calls === null ? null : decodeModelCalls(calls) }
}
export const decodeRunDetail = (value: unknown): RunDetail =>
  withModelCalls(decode(value, detailCheck, DETAIL_BYTES))
export const decodeRunFindings = (value: unknown): RunFindings => decode(value, findingsCheck)
export const decodeRunComparison = (value: unknown): RunComparison => decode(value, comparisonCheck)
export const decodeRunList = (value: unknown): { runs: RunSummary[]; next_cursor: string | null } =>
  decode(value, shape({ runs: array(50, summaryCheck), next_cursor: nullable(text(2048)) }))

/** A window's series: the three lists are as long as each other (`RunSignalSeries`). */
const windowSeries: Check = (value) =>
  shape({
    part_id: nullable(uuid),
    device_id: text(512),
    signal: text(128),
    unit: nullable(text(32, 0)),
    t_ms: array(2000, safeInteger),
    lo: array(2000, finite),
    hi: array(2000, finite)
  })(value) &&
  object(value) &&
  [value.lo, value.hi].every(
    (list) => (list as unknown[]).length === (value.t_ms as unknown[]).length
  )
const windowCheck = shape({
  from_ms: count(),
  to_ms: count(),
  bucket_ms: atLeastOne,
  source: oneOf('manifest', 'recording', 'overview'),
  truncated: flag,
  t0: nullable(timestamp),
  series: array(64, windowSeries)
})
export const decodeRunWindow = (value: unknown): RunSignalWindow => decode(value, windowCheck)
export const decodeWriteUpResult = (value: unknown): { write_up: RunWriteUp; stored: boolean } =>
  decode(value, shape({ write_up: writeUpCheck, stored: flag }))

function validClock(hour: number, minute: number, second: number): boolean {
  return hour <= 23 && minute <= 59 && second <= 59
}
