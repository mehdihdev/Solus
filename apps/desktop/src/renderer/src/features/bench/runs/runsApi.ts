import {
  decodeRunSummary,
  decodeRunDetail,
  decodeRunFindings,
  decodeRunComparison,
  decodeRunList,
  decodeRunWindow,
  decodeWriteUpResult
} from './runDecoders'
export { comparableRuns, runSubjectRoot } from './runDecoders'
import { api } from '../../../lib/api/client'
import type { RobotPull } from '../robotlink/robotLinkWire'
/** What a run is of (docs/api/bench-runs.md): `root_id` is the robot, or the part itself for
 * `part`; a run of parts of several roots has none. A pre-P1 response carries no subject. */
export interface RunSubject {
  kind: 'robot' | 'part' | 'parts' | 'recording'
  root_id: string | null
  part_ids: string[]
  source: 'live' | 'sim_session' | 'recording'
}
/** What a simulated run was run with (`RunManifest.sim`). */
export interface RunSimInfo {
  provider: string
  family?: string | null
  version?: string | null
  model_sha256?: string | null
  scene_ref?: string | null
  routine?: Record<string, unknown>
}
export interface RunSummary {
  id: string
  /** Set only for a robot run. */
  robot_id: string | null
  subject?: RunSubject | null
  /** The first is `session_id`. */
  session_ids?: string[]
  session_id: string | null
  name: string
  origin: 'live' | 'recorded' | 'synthetic' | 'sim'
  status: 'running' | 'completed' | 'truncated' | 'interrupted'
  started_at: string
  ended_at: string | null
  packet_count: number
  drop_count: number
  /** The packets the capture took (from version 3); `packet_count` is the sample the manifest holds. */
  recorded_count?: number | null
  artifact_id: string | null
  /** True for the run its robot's envelopes are learned from; start/import/live-stop omit it. */
  baseline?: boolean
  pinned?: boolean
  /** Read side: whether the recording keeps every sample or only the overview. */
  recording_mode?: RecordingMode | null
}
export type RecordingMode = 'full' | 'overview_only'
export interface RunPacket {
  device_id: string
  timestamp: string
  values: Record<string, number>
  units: Record<string, string>
  seq?: number | null
  schema_version?: number
  /** The producer's own timestamp as sent; present only when the session placed the packet
   * (`timestamp` is then on the session's time axis). Absent for a host source. */
  producer_at?: string | null
}
/** One move of a device's clock: from this `seq` on, producer time plus `offset_us`. */
export interface RunClockSegment {
  from_seq: number | null
  offset_us: number
}
/** How one device's packets were placed on the run's time axis (manifest version 2). */
export interface RunClock {
  source: string
  device_id: string
  basis: 'wall' | 'since_boot' | 'recorded'
  stamped_by: 'host' | 'device' | 'unknown'
  method: string | null
  offset_us: number | null
  jitter_us: number | null
  modulus_us: number | null
  wraps: number
  resets: number
  segments: RunClockSegment[]
}
export interface SensorReference {
  artifact_id: string
  timestamp: string
  kind: 'camera' | 'lidar'
  device_id: string
  /** A sensor's own recording (a camera's video segment); the size and frame count are absent on a P4 row. */
  segment?: {
    from_at: string
    to_at: string
    codec: string
    producer: string
    width?: number | null
    height?: number | null
    frame_count?: number | null
  } | null
}
/** One (device, signal) of a run on the overview grid: the low and high of each bucket, null
 * where nothing arrived. */
export interface RunOverviewRow {
  device_id: string
  signal: string
  unit: string | null
  count: number
  first_at: string
  last_at: string
  min: number
  max: number
  lo: Array<number | null>
  hi: Array<number | null>
}
/** One uploaded piece of the full-rate recording. */
export interface RunRecordingSegment {
  artifact_id: string
  index: number
  from_at: string
  to_at: string
  message_count: number
  bytes: number
}
/** A stretch the full-rate recording did not write, with the count of messages lost in it. */
export interface RunSegmentGap {
  from_at: string
  to_at: string
  count: number
}
export type RunStopReason = 'session_cap' | 'segment_limit' | 'writer_failed' | 'interrupted'
export interface RunRecordingState {
  mode: RecordingMode
  segments: RunRecordingSegment[]
  gaps: RunSegmentGap[]
  bytes: number
  written: number
  dropped: number
  stopped_at: string | null
  stop_reason: RunStopReason | null
  overview_only_reason: 'project_cap' | 'spool_unavailable' | null
  /** The video the run took (P5); absent on a P4 detail. */
  sensor_bytes?: number
  sensor_dropped?: number
  sensor_gaps?: RunSegmentGap[]
  sensor_stopped_at?: string | null
  sensor_stop_reason?: RunStopReason | null
  /** The pull of the run's robot copy (P10, K15); absent or null for a run with none. */
  robot?: RobotPull | null
}
/** One thing the snapshot at Record states: a recorded value, or why none is known. */
export interface RunRevision {
  what: 'firmware_build' | 'code_commit' | 'working_copy' | 'cad_revision' | 'config_version'
  subject_id: string | null
  subject_name: string | null
  state: 'recorded' | 'unknown' | 'not_applicable'
  value: string | null
  label: string | null
  producer: string | null
  as_of: string | null
  reason: string | null
}
/** One line SOL wrote; the times count from the run's start. */
export interface WriteUpLine {
  text: string
  fact_ids: string[]
  part_ids: string[]
  finding_id: string | null
  from_ms: number | null
  to_ms: number | null
}
export interface RunWriteUp {
  version: 1
  state: 'writing' | 'written'
  sol_mode: 'guide' | 'expert'
  generated_at: string
  model_made: boolean
  plan_digest: string
  compared_with: string | null
  /** True when lines about parts the reader may not see were left out. */
  trimmed: boolean
  blocks: {
    what_happened: WriteUpLine[]
    findings: WriteUpLine[]
    comparison: WriteUpLine[] | null
    what_changed: WriteUpLine[] | null
    try_next: WriteUpLine[] | null
  }
}
export interface RunSignalWindow {
  from_ms: number
  to_ms: number
  bucket_ms: number
  source: 'manifest' | 'recording' | 'overview'
  truncated: boolean
  /** What the times count from when that is not the run's start. */
  t0: string | null
  series: Array<{
    part_id: string | null
    device_id: string
    signal: string
    unit: string | null
    t_ms: number[]
    lo: number[]
    hi: number[]
  }>
}
export interface RunManifest {
  /** 3 from P4 (overview, segments, revisions); 2 from P3 (it carries `clocks`); 1 before. */
  schema_version: 1 | 2 | 3
  robot_id: string | null
  subject?: RunSubject | null
  sim?: RunSimInfo | null
  started_at: string
  packets: RunPacket[]
  sensors: SensorReference[]
  parts: Array<{
    entity_id: string
    name: string
    device_id: string
    code_site?: string | null
    cad_revision?: string | null
  }>
  snapshots: Array<{
    entity_id: string
    kind: string
    name: string
    source_id?: string | null
    revision?: string | null
    data?: string | null
    /** SHA-256 of the snapshot's data, lower-case hex; null when the server did not state one. */
    digest?: string | null
  }>
  /** The graph findings the run's bench session raised while it ran (SOLUSDEV-321 P2-T7). */
  findings?: RunFindingRecord[]
  /** Version 2: one row per device whose packets the session placed or stamped. */
  clocks?: RunClock[]
  /** Version 3: every device the run took a packet of; older versions derive it from `packets`. */
  devices?: string[]
  /** Version 3: the width of an overview bucket (0: no overview). */
  overview_bucket_ms?: number
  overview?: RunOverviewRow[]
  /** Version 3: the cell `packets` was thinned to (0: every packet kept). */
  sample_cell_ms?: number
  segments?: RunRecordingSegment[]
  revisions?: RunRevision[]
  /** The hardware routine this run was filed under (SOLUSDEV-326 P8); null or absent for a
   *  run no routine filed. */
  routine?: RunRoutineRecord | null
}
/** What was approved, by whom, and how it ended (docs/api/bench-runs.md, "manifest.routine").
 *  `args` and `bounds` are the stored request: opaque here, never rendered as markup. */
export interface RunRoutineRecord {
  kind: 'jog' | 'sweep' | 'joint_trajectory'
  args: Record<string, unknown>
  bounds: Record<string, unknown>
  torque_limit_fraction: number
  approver_id: string
  confirmation_id: string
  from_sim_run?: string | null
  end_reason?: string | null
}
type FindingSeverity = 'info' | 'warning' | 'critical'
/** One event window of a finding on the run's time axis; `derived` when built from the silence. */
export interface RunFindingOccurrence {
  from_at: string
  to_at: string
  derived: boolean
}
/** A candidate cause as the finding's evidence states it. */
export interface RunFindingCause {
  kind: string
  evidence_for: string[]
  evidence_against: string[]
}
export interface RunFindingRecord {
  finding_id: string
  rule_id: string
  /** Sorted: with the rule, what compare matches a finding on across runs. */
  subjects: string[]
  severity: FindingSeverity
  count: number
  first_seen: string
  last_seen: string
  headline?: string | null
  occurrences?: RunFindingOccurrence[]
  causes?: RunFindingCause[]
}
export interface RunFindingDelta {
  rule_id: string
  subjects: string[]
  change: 'new' | 'cleared' | 'persisting'
  severity: FindingSeverity
  baseline: { finding_id: string; count: number } | null
  candidate: { finding_id: string; count: number } | null
}
export interface RunDetail {
  summary: RunSummary
  manifest: RunManifest
  /** What the recorder kept of the session; absent on a run recorded before version 3. */
  recording?: RunRecordingState | null
  /** What SOL wrote when the session stopped, as this reader may see it. */
  write_up?: RunWriteUp | null
  /** The model calls the session made per known kind (the wire's `model_calls`); null when the
   * server withholds them, absent on an answer of a server that does not send them. */
  modelCalls?: Record<string, number> | null
}
export interface RunFindings {
  evidence_origin?: 'live' | 'recorded' | 'synthetic' | 'sim'
  findings: Array<{
    entity_id: string
    headline: string
    explanation: string
    detail: string
    code_site: string | null
    cad_revision: string | null
    evidence: Record<string, number | string | null>
  }>
  insufficient: Array<{ entity_id: string | null; reason: string }>
}
export interface RunComparison {
  config_changes: Array<{
    entity_id: string
    field: string
    before: string | number | null
    after: string | number | null
  }>
  source_snapshots_changed: boolean
  divergences: Array<{
    device_id: string
    signal: string
    aligned_samples: number
    max_difference: number
    unit: string | null
  }>
  clamp_attributions: Array<{
    entity_id: string
    explanation: string
    before_limit: number
    after_limit: number
  }>
  insufficient: Array<{ device_id: string; signal: string; reason: string }>
  finding_deltas?: RunFindingDelta[]
  /** What the candidate was compared against: a baseline run, or the routine's twin. */
  expected_source?: 'baseline_run' | 'definition' | 'sim'
  /** The real run read against its routine's twin, when exactly one side is the twin's. */
  evidence?: RunSimControl
}
type ResidualParameter = 'mass' | 'limit' | 'sensor_offset' | 'contact'
/** A part's residual against the twin's motion; the keys present depend on `status`. */
export interface RunResidual {
  status: 'attributed' | 'unattributed' | 'consistent' | 'insufficient'
  parameter: ResidualParameter | null
  reason?: string
  explained?: Partial<Record<ResidualParameter, number>>
  estimate?: Partial<Record<ResidualParameter, Record<string, number | string>>>
  residual_rms?: number
  samples?: number
}
/** Compare's simulation-as-the-control evidence (docs/api/bench-runs.md). Read the label with
 * the gap: `electrical_or_mechanical` beside a gap is a twin that models the fault and missed it. */
export interface RunSimControl {
  sim_result_id: string
  real_passed: boolean | null
  sim_passed: boolean | null
  task_passed: boolean | null
  sim_control:
    | 'electrical_or_mechanical'
    | 'software'
    | 'policy_or_perception'
    | 'consistent'
    | null
  /** Why there is no label, when there is none. */
  reason: string | null
  simulation_gap: boolean
  residuals: Record<string, RunResidual>
}
const path = (project: string): string => `/projects/${encodeURIComponent(project)}/bench/runs`
/** `subject`: an entity id; the runs whose root or recorded parts include it. */
export async function listRuns(
  project: string,
  cursor?: string,
  signal?: AbortSignal,
  subject?: string
): Promise<{ runs: RunSummary[]; next_cursor: string | null }> {
  const query = new URLSearchParams({
    limit: '50',
    ...(cursor ? { cursor } : {}),
    ...(subject ? { subject } : {})
  })
  return decodeRunList(await api.request<unknown>(`${path(project)}?${query}`, { signal }))
}
export async function startRun(
  project: string,
  body: { robot_id?: string; session_id?: string; session_ids?: string[]; name: string }
): Promise<RunSummary> {
  return decodeRunSummary(await api.request<unknown>(path(project), { method: 'POST', body }))
}
export async function stopRun(project: string, id: string): Promise<RunSummary> {
  return decodeRunSummary(
    await api.request<unknown>(`${path(project)}/${encodeURIComponent(id)}/stop`, {
      method: 'POST'
    })
  )
}
export async function importRun(
  project: string,
  body: { robot_id: string; artifact_id: string; name: string; origin: 'recorded' | 'synthetic' }
): Promise<RunSummary> {
  return decodeRunSummary(
    await api.request<unknown>(`${path(project)}/import`, { method: 'POST', body })
  )
}
export async function getRun(
  project: string,
  id: string,
  signal?: AbortSignal
): Promise<RunDetail> {
  return decodeRunDetail(
    await api.request<unknown>(`${path(project)}/${encodeURIComponent(id)}`, { signal })
  )
}
export async function runFindings(
  project: string,
  id: string,
  signal?: AbortSignal
): Promise<RunFindings> {
  return decodeRunFindings(
    await api.request<unknown>(`${path(project)}/${encodeURIComponent(id)}/findings`, { signal })
  )
}
/** `simResult`: a trajectory simulation of the routine, whose twin run stands in for the
 * baseline (R117). Omitted, the two runs compare as they always have. */
export async function compareRuns(
  project: string,
  baseline: string,
  candidate: string,
  simResult?: string
): Promise<RunComparison> {
  return decodeRunComparison(
    await api.request<unknown>(`${path(project)}/compare`, {
      method: 'POST',
      body: {
        baseline_id: baseline,
        candidate_id: candidate,
        ...(simResult ? { sim_result_id: simResult } : {})
      }
    })
  )
}
export interface RunWindowAsk {
  partIds: string[]
  signals?: string[]
  fromMs?: number
  toMs?: number
  points?: number
}
/** A bucketed window of some parts' signals, from the overview, the recording or the sample. */
export async function getRunWindow(
  project: string,
  id: string,
  ask: RunWindowAsk,
  signal?: AbortSignal
): Promise<RunSignalWindow> {
  const query = new URLSearchParams()
  for (const part of ask.partIds) query.append('part_ids', part)
  for (const name of ask.signals ?? []) query.append('signals', name)
  if (ask.fromMs !== undefined) query.set('from_ms', String(ask.fromMs))
  if (ask.toMs !== undefined) query.set('to_ms', String(ask.toMs))
  if (ask.points !== undefined) query.set('points', String(ask.points))
  return decodeRunWindow(
    await api.request<unknown>(`${path(project)}/${encodeURIComponent(id)}/window?${query}`, {
      signal
    })
  )
}
/** Writes the session's account again; `stored` is false for a reader who is not the recorder. */
export async function regenerateWriteUp(
  project: string,
  id: string,
  signal?: AbortSignal
): Promise<{ write_up: RunWriteUp; stored: boolean }> {
  return decodeWriteUpResult(
    await api.request<unknown>(`${path(project)}/${encodeURIComponent(id)}/narrate`, {
      method: 'POST',
      signal
    })
  )
}
