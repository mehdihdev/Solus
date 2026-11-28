/**
 * A session's stream rows as the bench reads them (bench-sessions.md §15, `streams`), and the
 * person's own camera sessions. The server counts and decides; nothing here measures. A row that
 * does not decode refuses the whole list, as the strict decoders of this folder do.
 */
import type { BenchSession } from '../../../lib/api/resources'
import type { SessionStream } from '../benchScreen.types'
import { decodeStreamFacts, STREAM_FACT_CHECKS, streamCodecFits } from '../robotlink/robotLinkWire'
import { benchWire, type WireCheck } from './benchPartViewsApi'

/** The most stream rows of one session the bench keeps (the server sends at most this many). */
export const MAX_SESSION_STREAM_ROWS = 32
const CAMERA_PROVIDER = 'local_media'
/** The largest video a stream row may state, and a decoded frame may be drawn at. */
export const MAX_VIDEO_WIDTH = 1280
export const MAX_VIDEO_HEIGHT = 720

const { count, finite, instant, isRecord, nullable, oneOf, shape, text, uuid } = benchWire

const bounded =
  (max: number): WireCheck =>
  (value) =>
    count(value) && (value as number) >= 1 && (value as number) <= max
const fpsCheck: WireCheck = (value) =>
  finite(value) && (value as number) > 0 && (value as number) <= 60
const optionalKey =
  (check: WireCheck): WireCheck =>
  (value) =>
    value === undefined || check(value)

/** Every key of the server's `SessionStreamOut`; `clock` and `producer` are checked and dropped. */
const rowShape = shape({
  stream_id: uuid,
  part_id: uuid,
  device_id: text(512),
  kind: oneOf('video', 'scan', 'points'),
  codec: text(64),
  width: nullable(bounded(MAX_VIDEO_WIDTH)),
  height: nullable(bounded(MAX_VIDEO_HEIGHT)),
  fps: nullable(fpsCheck),
  clock: optionalKey(shape({ basis: oneOf('wall'), stamped_by: oneOf('host', 'device') })),
  producer: optionalKey(text(128)),
  ...STREAM_FACT_CHECKS,
  status: oneOf('live', 'ended'),
  started_at: instant,
  ended_at: nullable(instant),
  end_reason: nullable(oneOf('closed', 'session_ended', 'refused')),
  units: count,
  bytes: count
})

/** An ended row says when and why; a live row says neither. */
function endedConsistently(row: Record<string, unknown>): boolean {
  const ended = row.status === 'ended'
  return (row.ended_at !== null) === ended && (row.end_reason !== null) === ended
}

function toStream(row: Record<string, unknown>): SessionStream {
  return {
    stream_id: row.stream_id as string,
    part_id: row.part_id as string,
    device_id: row.device_id as string,
    kind: row.kind as SessionStream['kind'],
    codec: row.codec as string,
    width: row.width as number | null,
    height: row.height as number | null,
    fps: row.fps as number | null,
    status: row.status as SessionStream['status'],
    started_at: row.started_at as string,
    ended_at: row.ended_at as string | null,
    end_reason: row.end_reason as SessionStream['end_reason'],
    units: row.units as number,
    bytes: row.bytes as number,
    ...decodeStreamFacts(row)
  }
}

function decodeRow(value: unknown): SessionStream {
  if (!isRecord(value) || !rowShape(value) || !endedConsistently(value) || !streamCodecFits(value))
    throw new Error('Invalid session stream row.')
  return toStream(value)
}

/** The stream rows of a session; none when it carries none. A bad row throws. */
export function decodeSessionStreams(session: BenchSession): SessionStream[] {
  const rows = session.streams
  if (rows === undefined) return []
  if (rows.length > MAX_SESSION_STREAM_ROWS)
    throw new Error('Invalid session streams: too many rows.')
  return rows.map(decodeRow)
}

/** Every session's stream rows, in order; a session whose list does not decode gives none. */
export function sessionStreamsOf(sessions: readonly BenchSession[] | null): SessionStream[] {
  return (sessions ?? []).flatMap((session) => {
    try {
      return decodeSessionStreams(session)
    } catch {
      return []
    }
  })
}

const isMyCameraSession = (session: BenchSession): boolean =>
  session.provider === CAMERA_PROVIDER && session.status === 'active' && session.mine === true

/**
 * Part id to session id, for each of the person's own active `local_media` sessions over its
 * `subject.part_ids`; the first such session wins. A teammate's camera session never opens this
 * computer's camera.
 */
export function cameraSessionsOf(
  sessions: readonly BenchSession[] | null
): ReadonlyMap<string, string> {
  const map = new Map<string, string>()
  for (const session of (sessions ?? []).filter(isMyCameraSession))
    for (const partId of session.subject?.part_ids ?? [])
      if (!map.has(partId)) map.set(partId, session.id)
  return map
}

/**
 * The ids of the person's own active `local_media` sessions that carry a `recording` (decision
 * 32: what "is recording" reads off the page is the session's own `recording`, per viewer).
 */
export function recordingSessionsOf(sessions: readonly BenchSession[] | null): ReadonlySet<string> {
  return new Set(
    (sessions ?? [])
      .filter((session) => isMyCameraSession(session) && session.recording != null)
      .map((session) => session.id)
  )
}
