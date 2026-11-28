/**
 * A session's link rows as the bench reads them (bench-sessions.md §7, `links`): rate, drops,
 * carrier, delay and clock for the Topology window, the Data check chips and a window's footer.
 * The server counts and measures; nothing here measures a rate, a drop or a clock. A row carries
 * more keys than the bench reads (`error`, `out_of_order`): they are left out, and a row that does
 * not decode is dropped by itself. A P3 key that is absent reads its P2 default; a clock that does
 * not decode reads unknown (null) and keeps its row. A robot link's P10 keys (and its `error`) are
 * read into `facts` by `robotLinkWire.decodeLinkFacts`, each alone.
 */
import type { BenchSession } from '../../../lib/api/resources'
import type { SessionLink, SessionLinkClock } from '../benchScreen.types'
import { decodeLinkFacts } from '../robotlink/robotLinkWire'
import { benchWire, type WireCheck } from './benchPartViewsApi'

/** The most link rows of one session the bench keeps (the server sends at most this many). */
const MAX_SESSION_LINKS = 16

export interface BenchLinkRow {
  sessionId: string
  /** True when the caller started the session: its links are on this computer. */
  mine: boolean
  link: SessionLink
}

const { count, finite, flag, instant, isRecord, nullable, oneOf, shape, text, uuid } = benchWire

/** The keys every link row has had since P2: one that does not decode drops the row. */
type P2Key = Exclude<keyof SessionLink, P3Key | 'facts'>
/** The keys P3 added: absent reads the default below. */
type P3Key = 'brain_id' | 'delay_ms' | 'resets' | 'wraps' | 'clock'

const LINK_FIELDS: Readonly<Record<P2Key, WireCheck>> = {
  source: text(256),
  device_ref: nullable(text(512, 0)),
  label: nullable(text(160, 0)),
  carrier: nullable(oneOf('serial', 'bus', 'sim', 'udp', 'ssh', 'local')),
  status: oneOf('connected', 'unreachable', 'stale'),
  rate_hz: nullable(finite),
  packets: count,
  dropped: nullable(count),
  lost_pct: nullable(finite),
  last_at: nullable(instant),
  resolved: flag
}
const LINK_KEYS = Object.keys(LINK_FIELDS) as P2Key[]

const P3_FIELDS: Readonly<Record<Exclude<P3Key, 'clock'>, WireCheck>> = {
  brain_id: nullable(uuid),
  delay_ms: nullable(finite),
  resets: count,
  wraps: count
}
const P3_DEFAULTS: Readonly<Pick<SessionLink, Exclude<P3Key, 'clock'>>> = {
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0
}
const P3_KEYS = Object.keys(P3_FIELDS) as Exclude<P3Key, 'clock'>[]

/** An instant that names its zone (`Z` or `±hh:mm`), as the server's aware times do. */
const awareInstant: WireCheck = (value) =>
  instant(value) && /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value as string)
const nonNegative: WireCheck = (value) => finite(value) && (value as number) >= 0

/** Exactly the seven keys of SessionLinkClock, each valid. */
const clockCheck = shape({
  state: oneOf('host', 'estimating', 'aligned', 'as_sent'),
  basis: oneOf('wall', 'since_boot', 'recorded'),
  stamped_by: oneOf('host', 'device', 'unknown'),
  offset_ms: nullable(finite),
  jitter_ms: nullable(nonNegative),
  method: nullable(text(32)),
  measured_at: nullable(awareInstant)
})

const decodeClock = (value: unknown): SessionLinkClock | null =>
  clockCheck(value) ? { ...(value as SessionLinkClock) } : null

function decodeP3(value: Record<string, unknown>): Omit<SessionLink, P2Key> | null {
  const read = (key: Exclude<P3Key, 'clock'>): unknown =>
    value[key] === undefined ? P3_DEFAULTS[key] : value[key]
  if (!P3_KEYS.every((key) => P3_FIELDS[key](read(key)))) return null
  const fields = Object.fromEntries(P3_KEYS.map((key) => [key, read(key)])) as typeof P3_DEFAULTS
  return { ...fields, clock: decodeClock(value.clock) }
}

function decodeLink(value: unknown): SessionLink | null {
  if (!isRecord(value) || !LINK_KEYS.every((key) => LINK_FIELDS[key](value[key]))) return null
  const p3 = decodeP3(value)
  if (p3 === null) return null
  const p2 = Object.fromEntries(LINK_KEYS.map((key) => [key, value[key]])) as Pick<
    SessionLink,
    P2Key
  >
  return { ...p2, ...p3, ...decodeLinkFacts(value) }
}

function sessionRows(session: BenchSession): BenchLinkRow[] {
  if (session.status === 'ended') return []
  return (session.links ?? [])
    .slice(0, MAX_SESSION_LINKS)
    .map(decodeLink)
    .filter((link): link is SessionLink => link !== null)
    .map((link) => ({ sessionId: session.id, mine: session.mine === true, link }))
}

/** The link rows of every session that has not ended, in session order. */
export function linkRows(sessions: readonly BenchSession[] | null): BenchLinkRow[] {
  return (sessions ?? []).flatMap(sessionRows)
}
