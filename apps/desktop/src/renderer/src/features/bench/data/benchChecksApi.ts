/**
 * A session's checks read (`GET /bench/sessions/{id}/checks`, bench-sessions.md §8): what the
 * session's evaluator could and could not judge, per part. The bench draws "in range", "not
 * checked" and the Data check chips from this read and never from a comparison of its own.
 * Decoded strictly, with the caps of the wire.
 */
import { api } from '../../../lib/api/client'
import { benchWire } from './benchPartViewsApi'

/** One need of one rule the part could not meet; `text` is the server's sentence. */
export interface UnmetNeed {
  rule_id: string
  kind: 'channel' | 'relation' | 'fact'
  name: string
  set_in: string | null
  text: string
}

export interface CheckChannel {
  name: string
  unit: string | null
}

/** A reference the part was judged against, and where it came from. */
export interface CheckReference {
  channel: string | null
  quantity: string | null
  slot: 'nominal' | 'warn' | 'limit' | 'rate'
  source: string
  /** True when a rule compares the quantity's value with this bound; a missing key reads false. */
  judged: boolean
}

/** Channels left out of judging: in an unknown unit, or stamped in the future. */
export interface CheckDropped {
  off_unit: string[]
  future: string[]
}

export interface PartCheck {
  part_id: string
  root_id: string
  channels: CheckChannel[]
  references: CheckReference[]
  unmet: UnmetNeed[]
  dropped: CheckDropped
  rules_skipped: number
  /** Rules that cannot apply to the part (no channel of any quantity they read), so their needs
   * are in no list here (decision 33). The decoder reads an older server's missing key as 0. */
  set_aside?: number
  /** A list above was cut to its cap. */
  truncated: boolean
}

export interface SessionChecks {
  session_id: string
  parts: PartCheck[]
  /** Null before the session's first assessment. */
  assessed_at: string | null
  /** The session had more than 64 parts. */
  truncated: boolean
}

const { array, count, flag, instant, nullable, oneOf, shape, text, uuid } = benchWire
const MAX_PARTS = 64
const MAX_CHANNELS = 64
const MAX_REFERENCES = 128
const MAX_UNMET = 128
const MAX_DROPPED = 32

const unmetCheck = shape({
  rule_id: text(128),
  kind: oneOf('channel', 'relation', 'fact'),
  name: text(160),
  set_in: nullable(text(300, 0)),
  text: text(400)
})
/** A key an older server leaves out: absent, or a boolean. */
const maybeFlag = (value: unknown): boolean => value === undefined || flag(value)
/** A count an older server leaves out: absent, or a whole number from 0. */
const maybeCount = (value: unknown): boolean => value === undefined || count(value)
const referenceCheck = shape({
  channel: nullable(text(128, 0)),
  quantity: nullable(text(32, 0)),
  slot: oneOf('nominal', 'warn', 'limit', 'rate'),
  source: text(32),
  judged: maybeFlag
})
const droppedCheck = shape({
  off_unit: array(MAX_DROPPED, text(256, 0)),
  future: array(MAX_DROPPED, text(256, 0))
})
const partCheck = shape({
  part_id: uuid,
  root_id: uuid,
  channels: array(MAX_CHANNELS, shape({ name: text(128), unit: nullable(text(32, 0)) })),
  references: array(MAX_REFERENCES, referenceCheck),
  unmet: array(MAX_UNMET, unmetCheck),
  dropped: droppedCheck,
  rules_skipped: count,
  set_aside: maybeCount,
  truncated: flag
})
const checksCheck = shape({
  session_id: uuid,
  parts: array(MAX_PARTS, partCheck),
  assessed_at: nullable(instant),
  truncated: flag
})

/** Every key an older server leaves out stated: a reference's `judged` reads false, a part's
 * `set_aside` 0. */
function withDefaults(checks: SessionChecks): SessionChecks {
  return {
    ...checks,
    parts: checks.parts.map((part) => ({
      ...part,
      references: part.references.map((ref) => ({ ...ref, judged: ref.judged === true })),
      set_aside: part.set_aside ?? 0
    }))
  }
}

export function decodeSessionChecks(value: unknown): SessionChecks {
  if (!checksCheck(value))
    throw new Error('Invalid session checks response; the bench could not read it safely.')
  return withDefaults(value as SessionChecks)
}

/** The checks of one session the caller sees; an unknown or hidden session is the client's 404. */
export async function fetchSessionChecks(
  projectId: string,
  sessionId: string
): Promise<SessionChecks> {
  const project = encodeURIComponent(projectId)
  const session = encodeURIComponent(sessionId)
  return decodeSessionChecks(
    await api.request<unknown>(`/projects/${project}/bench/sessions/${session}/checks`)
  )
}
