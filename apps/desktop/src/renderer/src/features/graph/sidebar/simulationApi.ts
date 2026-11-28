// The Simulation panel's client (SOLUSDEV-330 P9, spec 1.12): the read route
// `GET /projects/{id}/bench/simulation` (1.11) decoded strictly, a stored test (1.3) read from
// its `.solus` entry, its status words (1.13) and the words for its parts.
import { api, type ApiClient } from '../../../lib/api/client'
import type { SolusEntry } from '../../../lib/api/resources'
import { relativeTime } from '../../../lib/relativeTime'
import { withinCodePoints } from '../../bench/data/benchText'
import { SIMULATION_COPY } from './simulationCopy.constants'

export interface SimulatorRow {
  provider: string
  onServer: boolean
  installed: boolean | null
  version: string | null
  connected: boolean
  runnable: boolean
  ownedRunning: number
  attachedRunning: number
  reason: string | null
}
export interface SceneRow {
  id: string
  name: string
  robotId: string | null
  robotName: string | null
  parts: number
  joints: number
  compiled: boolean
}
export interface SceneFileRow {
  provider: string
  ref: string
}
export interface BenchSimulation {
  runner: boolean
  companion: 'connected' | 'not_connected' | 'timed_out'
  simulators: SimulatorRow[]
  scenes: SceneRow[]
  scenesMore: number
  files: SceneFileRow[]
  filesMore: number
  filesDropped: number
  roots: number | null
  ownedWorld: { provider: string; yours: boolean } | null
}
const REASONS = [
  'no_part_checked',
  'rules_not_checkable',
  'other_routine',
  'not_finished',
  'test_changed',
  'not_started',
  'routine_ended',
  'routine_limited',
  'not_in_graph'
] as const
export type NotJudgedReason = (typeof REASONS)[number]
/** Where a test ran, or is running: the simulator, or the robot through its routine's card. */
export type TestWhere = 'sim' | 'hardware'
export interface StoredTestRow {
  entryId: string
  entityId: string | null
  name: string
  partIds: string[]
  clauses: number
  rules: string[]
  result: {
    verdict: 'passed' | 'failed' | 'not_judged'
    where: TestWhere
    at: string
    failingCount: number
    reason: string | null
  } | null
  running: { where: TestWhere; expiresAt: string } | null
}

/* ---------------- checks (the strict decoder style of bench/runs/runDecoders.ts) ---------------- */
type Check = (value: unknown) => boolean
type Fields = Record<string, unknown>
const isFields = (value: unknown): value is Fields =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const bool: Check = (value) => typeof value === 'boolean'
const counted: Check = (value) => Number.isSafeInteger(value) && (value as number) >= 0
function words(max: number, min = 1): Check {
  return (value) => withinCodePoints(value, max, min)
}
function real(low: number, high: number): Check {
  return (value) =>
    typeof value === 'number' && Number.isFinite(value) && value >= low && value <= high
}
function orNull(check: Check): Check {
  return (value) => value === null || check(value)
}
/** A key the server writes with a default (absent on an older payload). */
function orAbsent(check: Check): Check {
  return (value) => value === undefined || value === null || check(value)
}
function among(...items: readonly unknown[]): Check {
  return (value) => items.includes(value)
}
function matching(pattern: RegExp): Check {
  return (value) => typeof value === 'string' && pattern.test(value)
}
const UUID = matching(/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i)
const DIGEST = matching(/^[0-9a-f]{64}$/)
const PROVIDER = matching(/^[a-z][a-z0-9_]{0,31}$/)
const RULE_ID = matching(/^[a-z][a-z0-9_]{0,63}$/)
const AT = (value: unknown): boolean =>
  matching(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/)(value) &&
  Number.isFinite(Date.parse(value as string))
const list =
  (min: number, max: number, check: Check, unique = false): Check =>
  (value) =>
    Array.isArray(value) &&
    value.length >= min &&
    value.length <= max &&
    value.every(check) &&
    (!unique || new Set(value).size === value.length)
/** Every key known, every field right: an unknown key is refused. */
function record(fields: Record<string, Check>): Check {
  return (value) =>
    isFields(value) &&
    Object.keys(value).every((key) => Object.hasOwn(fields, key)) &&
    Object.entries(fields).every(([key, check]) => check(value[key]))
}
/** The routine tool's `RelPath` (1.11): at most 16 plain components, no dotfile, no root. */
const PATH_PART = matching(/^[^./\\][^/\\]*$/)
const RELATIVE_PATH: Check = (value) =>
  withinCodePoints(value, 512) && list(1, 16, PATH_PART)((value as string).split('/'))

/* ---------------- the read route (1.11) ---------------- */
const SIMULATOR = record({
  provider: PROVIDER,
  on_server: bool,
  installed: orNull(bool),
  // The companion's own word (untrusted): an empty one degrades to "no version", not a bad panel.
  version: orNull(words(64, 0)),
  connected: bool,
  runnable: bool,
  owned_running: counted,
  attached_running: counted,
  reason: orNull(words(300))
})
const SCENE = record({
  id: UUID,
  name: words(120),
  robot_id: orNull(UUID),
  robot_name: orNull(words(120)),
  parts: counted,
  joints: counted,
  compiled: bool
})
const SCENE_FILE = record({ provider: PROVIDER, ref: RELATIVE_PATH })
const SIMULATION = record({
  runner: bool,
  companion: among('connected', 'not_connected', 'timed_out'),
  simulators: list(0, 8, SIMULATOR),
  scenes: list(0, 200, SCENE),
  scenes_more: counted,
  files: list(0, 500, SCENE_FILE),
  files_more: counted,
  files_dropped: counted,
  roots: orNull(counted),
  owned_world: orNull(record({ provider: PROVIDER, yours: bool }))
})
const INVALID_SIMULATION = 'Invalid simulation response; it could not be read safely.'

/** The same object with the server's snake_case keys in the client's camelCase, at every depth.
 *  Only ever given a value its check has passed, so every key is one the shape names. */
function camelCased(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(camelCased)
  if (!isFields(value)) return value
  return Object.fromEntries(
    Object.entries(value).map(([key, item]) => [
      key.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase()),
      camelCased(item)
    ])
  )
}

/** The read route's answer, strictly: an unknown key or a bound past 1.11's throws. */
export function decodeBenchSimulation(raw: unknown): BenchSimulation {
  if (!SIMULATION(raw)) throw new Error(INVALID_SIMULATION)
  return camelCased(raw) as BenchSimulation
}

export async function getBenchSimulation(
  projectId: string,
  client: ApiClient = api
): Promise<BenchSimulation> {
  const path = `/projects/${encodeURIComponent(projectId)}/bench/simulation`
  return decodeBenchSimulation(await client.request<unknown>(path))
}

/* ---------------- a stored test (1.3) ---------------- */
const RADIANS = real(-1000, 1000)
const SEVERITY = among('info', 'warning', 'critical')
const WAYPOINT = record({
  t_s: real(0, 60),
  targets: list(1, 16, record({ part_id: UUID, rad: RADIANS }))
})
const SWEEP = record({
  part_id: UUID,
  lower_rad: RADIANS,
  upper_rad: RADIANS,
  speed_rad_s: (value) => real(0, 1000)(value) && (value as number) > 0
})
const ROUTINE = record({
  kind: among('joint_trajectory', 'sweep'),
  duration_s: real(1, 60),
  waypoints: orAbsent(list(0, 16, WAYPOINT)),
  sweep: orAbsent(SWEEP)
})
const CLAUSE = record({
  rule_ids: list(1, 18, RULE_ID, true),
  part_ids: list(0, 16, UUID, true),
  severity_at_least: orAbsent(SEVERITY)
})
const SPEC = record({
  schema_version: orAbsent(among(1)),
  part_ids: list(1, 16, UUID, true),
  routine: ROUTINE,
  pass_rule: list(1, 8, CLAUSE),
  notes: orAbsent(words(1000, 0))
})
const FAILING = record({
  finding_id: UUID,
  rule_id: RULE_ID,
  part_id: UUID,
  severity: SEVERITY,
  at: AT
})
const RESULT_FIELDS = record({
  verdict: among('passed', 'failed', 'not_judged'),
  where: among('sim', 'hardware'),
  at: AT,
  fingerprint: DIGEST,
  session_id: orNull(UUID),
  run_id: orNull(UUID),
  sim_run_id: orNull(UUID),
  failing: list(0, 8, FAILING),
  failing_count: counted,
  reason: orNull(among(...REASONS)),
  // The routine's own end word (a hardware result only); the panel does not use it.
  routine_end: orAbsent(matching(/^[a-z][a-z0-9_]{0,31}$/))
})
/** A reason exactly when not judged; failing findings only on a failure. */
const RESULT: Check = (value) => {
  if (!RESULT_FIELDS(value)) return false
  const result = value as Fields
  const notJudged = result.verdict === 'not_judged'
  const failingFits = result.verdict === 'failed' || (result.failing as unknown[]).length === 0
  return notJudged === (result.reason !== null) && failingFits
}
const RUNNING = record({
  session_id: UUID,
  run_id: orNull(UUID),
  started_by: UUID,
  started_at: AT,
  expires_at: AT,
  fingerprint: DIGEST,
  routed_digest: DIGEST,
  provider: PROVIDER,
  opened_session: bool,
  opened_recording: bool,
  // Written by a newer server; the panel does not use it.
  scene_ref: orAbsent(words(512, 0)),
  // Where the test runs and, on hardware, the robot: a sim mark carries neither key, a hardware
  // mark both (an explicit `where: 'sim'` with `robot_id: null` is tolerated).
  where: orAbsent(among('sim', 'hardware')),
  robot_id: orAbsent(UUID)
})
const STORED_TEST = record({
  schema_version: orAbsent(among(1)),
  spec: SPEC,
  fingerprint: DIGEST,
  last_result: orAbsent(RESULT),
  running: orAbsent(RUNNING)
})

function resultOf(raw: unknown): StoredTestRow['result'] {
  if (!isFields(raw)) return null
  return {
    verdict: raw.verdict as 'passed' | 'failed' | 'not_judged',
    where: raw.where as TestWhere,
    at: raw.at as string,
    failingCount: raw.failing_count as number,
    reason: raw.reason as string | null
  }
}

/** A `tests` entry's row, or null when its payload does not parse (the panel says so). */
export function decodeStoredTest(entry: SolusEntry): StoredTestRow | null {
  if (entry.section !== 'tests' || !words(120)(entry.text)) return null
  if (!STORED_TEST(entry.payload)) return null
  const stored = entry.payload as Fields
  const spec = stored.spec as Fields
  const clauses = spec.pass_rule as Fields[]
  const running = stored.running as Fields | null | undefined
  return {
    entryId: entry.id,
    entityId: entry.entity_id,
    name: entry.text as string,
    partIds: [...(spec.part_ids as string[])],
    clauses: clauses.length,
    rules: [...new Set(clauses.flatMap((clause) => clause.rule_ids as string[]))].sort(),
    result: resultOf(stored.last_result),
    running: running
      ? {
          where: (running.where as TestWhere | null | undefined) ?? 'sim',
          expiresAt: running.expires_at as string
        }
      : null
  }
}

/* ---------------- words ---------------- */

function verdictWords(result: NonNullable<StoredTestRow['result']>, now: number): string {
  const { status } = SIMULATION_COPY
  const words = result.where === 'hardware' ? status.onHardware : status
  const ago = relativeTime(result.at, now)
  if (result.verdict === 'passed') return words.passed(ago)
  if (result.verdict === 'failed') return words.failed(ago, result.failingCount)
  const why = status.why[result.reason as NotJudgedReason] ?? result.reason ?? ''
  return status.notJudged(why)
}

/** A test's mark that has not expired: it is running, in sim or on hardware. */
export function isTestRunning(row: StoredTestRow, now: number): boolean {
  return row.running !== null && now < Date.parse(row.running.expiresAt)
}

/** 1.13: running until its mark expires (the server's `is_running`), then by the last verdict. */
export function testStatus(row: StoredTestRow, now: number): string {
  const { status } = SIMULATION_COPY
  if (row.running) {
    const words = row.running.where === 'hardware' ? status.onHardware : status
    return isTestRunning(row, now) ? words.running : words.unfinished
  }
  return row.result ? verdictWords(row.result, now) : status.never
}

/** A part's name from the viewer's own snapshot, else `missing`: the words for a part they cannot
 *  see once the snapshot is read, or for one not read yet. */
export function partWords(
  partIds: readonly string[],
  names: ReadonlyMap<string, string>,
  missing: string = SIMULATION_COPY.tests.hiddenPart
): string[] {
  return partIds.map((id) => names.get(id) ?? missing)
}
