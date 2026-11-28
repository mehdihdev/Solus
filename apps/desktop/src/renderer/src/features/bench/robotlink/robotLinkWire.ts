/**
 * The robot link's shapes on the desktop (SOLUSDEV-330 P10, spec 1.10, 1.12, 1.13, 1.19), decoded
 * by hand over `unknown`. The server's shapes win: a link row's P10 key that does not decode reads
 * its default and drops nothing else of the row (as P3's clock); a stream row's P10 key and the
 * answers of R1 to R4 are strict, an unknown key or a value out of its bound refusing the whole
 * answer. Every string from a robot computer stays data: callers render it as React text only.
 */
import type {
  EncoderWord,
  LinkFallbackReason,
  SessionLink,
  SessionLinkFacts,
  SessionStream
} from '../benchScreen.types'
import { benchWire, type WireCheck } from '../data/benchPartViewsApi'
import { LINK_ERRORS } from './robotLinkCopy.constants'

const { array, count, finite, flag, isRecord, nullable, oneOf, shape, uuid } = benchWire

/** Video streams a link carries (`MAX_CAMERAS`, 1.2); the encoders of a row are at most this many. */
const MAX_CAMERAS = 4
/** Segments of one robot recording (`ROBOT_SEGMENTS`, 1.2). */
const ROBOT_SEGMENTS = 1024
/** The gaps a pull may say it filled (`ROBOT_FILLED_GAPS`, K14); the server stores more as this. */
export const ROBOT_FILLED_GAPS = 10_000
/** Leftover recordings R1 names (`LEFTOVERS_MAX`, 1.2). */
const LEFTOVERS_MAX = 64
const MAX_ENCODER_CPU_PCT = 1600
const VIDEO_CODEC = /^(?:avc1\.[0-9A-Fa-f]{6}|vp8)$/
const ENCODERS: readonly EncoderWord[] = ['hardware', 'x264', 'vp8']
const FALLBACKS: readonly LinkFallbackReason[] = [
  'udp_silent',
  'udp_stopped',
  'ssh_only',
  'no_cipher'
]
const PULL_STATES = [
  'waiting',
  'pulling',
  'converting',
  'filing',
  'done',
  'cancelled',
  'failed',
  'left',
  'deleted'
] as const
const STOP_REASONS = [
  'run_cap',
  'total_cap',
  'disk',
  'session_cap',
  'project_cap',
  'digest',
  'unreachable',
  'converter_failed',
  'cancelled'
] as const

export type RobotPullState = (typeof PULL_STATES)[number]
export type RobotPullStopReason = (typeof STOP_REASONS)[number]
const ACTIVE_STATES: ReadonlySet<RobotPullState> = new Set([
  'waiting',
  'pulling',
  'converting',
  'filing'
])

/** `RunRecording.robot` (1.12, K14): the pull of a run's robot copy; `brain_id` null when hidden.
 *  `filled_gaps` and `filled_ms` count the merged spans of time the copy filled, and their length. */
export interface RobotPull {
  brain_id: string | null
  state: RobotPullState
  bytes_done: number
  bytes_total: number
  segments_done: number
  segments_total: number
  stopped_reason: RobotPullStopReason | null
  filled_ms: number
  filled_gaps: number
  updated_at: string
}

/** True while the server is still at the pull: waiting, pulling, converting or filing. */
export const robotPullActive = (pull: RobotPull | null | undefined): boolean =>
  pull !== null && pull !== undefined && ACTIVE_STATES.has(pull.state)

/** One of R1's leftover recordings on a robot computer (1.13). */
export interface RobotRecording {
  brain_id: string
  run_id: string
  started_at: string
  bytes: number
  segments: number
  complete: boolean
  state: 'left' | 'pulling'
}

/** R1's answer: the person's own leftovers, and the rest counted, not named. */
export interface RobotRecordings {
  recordings: RobotRecording[]
  others: number
  others_bytes: number
}

const awareInstant: WireCheck = (value) =>
  benchWire.instant(value) && /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value as string)
const atMost =
  (max: number): WireCheck =>
  (value) =>
    count(value) && (value as number) <= max
const optionalKey =
  (check: WireCheck): WireCheck =>
  (value) =>
    value === undefined || check(value)
const cpuCheck: WireCheck = (value) =>
  finite(value) && (value as number) >= 0 && (value as number) <= MAX_ENCODER_CPU_PCT

/** A video stream's codec: `avc1.` and 6 hex digits of either case, or `vp8`. */
export const isVideoCodec: WireCheck = (value) =>
  typeof value === 'string' && VIDEO_CODEC.test(value)

/** A video row holds a video codec; a scan or points row keeps the P5 rule (text). */
export const streamCodecFits = (row: Record<string, unknown>): boolean =>
  row.kind !== 'video' || isVideoCodec(row.codec)

const LINK_FACT_CHECKS: Readonly<Record<keyof SessionLinkFacts, WireCheck>> = {
  late: count,
  rejected: count,
  fallback_reason: nullable(oneOf(...FALLBACKS)),
  error: nullable(oneOf(...LINK_ERRORS)),
  encoders: array(MAX_CAMERAS, oneOf(...ENCODERS)),
  via_brain_id: nullable(uuid)
}
const LINK_FACT_DEFAULTS: Readonly<SessionLinkFacts> = {
  late: 0,
  rejected: 0,
  fallback_reason: null,
  error: null,
  encoders: [],
  via_brain_id: null
}
/** The keys whose presence marks a P10 link row (`error` alone is any link's). */
const P10_LINK_KEYS = ['late', 'rejected', 'fallback_reason', 'encoders', 'via_brain_id'] as const

function readFact<K extends keyof SessionLinkFacts>(
  row: Record<string, unknown>,
  key: K
): SessionLinkFacts[K] {
  const value = row[key]
  if (value === undefined || !LINK_FACT_CHECKS[key](value)) return LINK_FACT_DEFAULTS[key]
  return (Array.isArray(value) ? [...value] : value) as SessionLinkFacts[K]
}

/** A link row's P10 keys, each read alone; none when the row carries none of them. */
export function decodeLinkFacts(row: Record<string, unknown>): Pick<SessionLink, 'facts'> {
  if (!P10_LINK_KEYS.some((key) => row[key] !== undefined)) return {}
  return {
    facts: {
      late: readFact(row, 'late'),
      rejected: readFact(row, 'rejected'),
      fallback_reason: readFact(row, 'fallback_reason'),
      error: readFact(row, 'error'),
      encoders: readFact(row, 'encoders'),
      via_brain_id: readFact(row, 'via_brain_id')
    }
  }
}

/** A stream row's P10 keys (1.10), checked with the row; the server leaves out a null one. */
export const STREAM_FACT_CHECKS = {
  brain_id: optionalKey(nullable(uuid)),
  encoder: optionalKey(nullable(oneOf(...ENCODERS))),
  encoder_cpu_pct: optionalKey(nullable(cpuCheck))
} as const satisfies Record<string, WireCheck>
const STREAM_FACT_KEYS = Object.keys(STREAM_FACT_CHECKS) as (keyof typeof STREAM_FACT_CHECKS)[]

const stampedBy = (row: Record<string, unknown>): unknown =>
  isRecord(row.clock) ? row.clock.stamped_by : undefined

/** A checked stream row's robot computer keys; none for a P5 row. */
export function decodeStreamFacts(row: Record<string, unknown>): Pick<SessionStream, 'facts'> {
  const device = stampedBy(row) === 'device'
  if (!device && !STREAM_FACT_KEYS.some((key) => row[key] !== undefined)) return {}
  const read = (key: (typeof STREAM_FACT_KEYS)[number]): unknown => row[key] ?? null
  return {
    facts: {
      stamped_by: device ? 'device' : 'host',
      brain_id: read('brain_id') as string | null,
      encoder: read('encoder') as EncoderWord | null,
      encoder_cpu_pct: read('encoder_cpu_pct') as number | null
    }
  }
}

/** A run's `recording.robot`, strict: the run decoder (`runs/runDecoders.ts`) holds the key with it. */
export const robotPullCheck: WireCheck = shape({
  brain_id: nullable(uuid),
  state: oneOf(...PULL_STATES),
  bytes_done: count,
  bytes_total: count,
  segments_done: atMost(ROBOT_SEGMENTS),
  segments_total: atMost(ROBOT_SEGMENTS),
  stopped_reason: nullable(oneOf(...STOP_REASONS)),
  filled_ms: count,
  filled_gaps: atMost(ROBOT_FILLED_GAPS),
  updated_at: awareInstant
})
const recordingCheck = shape({
  brain_id: uuid,
  run_id: uuid,
  started_at: awareInstant,
  bytes: count,
  segments: atMost(ROBOT_SEGMENTS),
  complete: flag,
  state: oneOf('left', 'pulling')
})
const recordingsCheck = shape({
  recordings: array(LEFTOVERS_MAX, recordingCheck),
  others: count,
  others_bytes: count
})
const pullAnswerCheck = shape({ state: oneOf(...PULL_STATES) })
const removedCheck = shape({ removed: atMost(ROBOT_SEGMENTS) })

function strict<T>(check: WireCheck, what: string, value: unknown): T {
  if (!check(value)) throw new Error(`Invalid ${what}; the bench could not read it safely.`)
  return value as T
}

/** A run's `recording.robot`: null for a run with no robot copy; a malformed one throws. */
export function decodeRobotPull(value: unknown): RobotPull | null {
  if (value === null || value === undefined) return null
  return { ...strict<RobotPull>(robotPullCheck, 'robot pull', value) }
}

/** R1's answer, copied; a malformed one throws. */
export function decodeRobotRecordings(value: unknown): RobotRecordings {
  const answer = strict<RobotRecordings>(recordingsCheck, 'robot recordings', value)
  return { ...answer, recordings: answer.recordings.map((row) => ({ ...row })) }
}

/** R2's and R3's answer: the pull's state. */
export function decodePullAnswer(value: unknown): RobotPullState {
  return strict<{ state: RobotPullState }>(pullAnswerCheck, 'pull answer', value).state
}

/** R4's answer: the segments removed on the robot. */
export function decodeRemovedAnswer(value: unknown): number {
  return strict<{ removed: number }>(removedCheck, 'delete answer', value).removed
}
