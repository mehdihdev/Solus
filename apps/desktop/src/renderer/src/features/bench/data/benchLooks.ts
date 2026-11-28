/**
 * A session's looks and model calls as the bench reads them (SOLUSDEV-330 P7, spec 1.12 and
 * 1.17; bench-sessions.md §7, its owner only). The server counts and decides; nothing here
 * measures. `looks` decodes strictly (an unknown key or a value outside its bound throws); an
 * absent or null `looks` reads null, an absent `model_calls` reads no calls.
 */
import { benchWire, type WireCheck } from './benchPartViewsApi'

export type LookNote = 'cap_reached' | 'budget' | 'rate_limited' | 'breaker' | 'turn' | 'no_picture'

export interface SessionLooks {
  used: number
  cap: number
  cadenceS: number
  testRunning: boolean
  inFlight: string | null
  watching: string | null
  watchingUntil: string | null
  lastAt: string | null
  note: LookNote | null
}

/** = the server's `LOOK_SESSION_CAP`: the most looks of one session. */
const LOOK_SESSION_CAP = 40
const CADENCE_MIN_S = 5
const CADENCE_MAX_S = 60
const NOTES: readonly LookNote[] = [
  'cap_reached',
  'budget',
  'rate_limited',
  'breaker',
  'turn',
  'no_picture'
]
/** = the server's `ModelCallKind`. */
const CALL_KINDS: ReadonlySet<string> = new Set(['notice', 'look', 'watch', 'narrator', 'summary'])

const { count, flag, instant, isRecord, nullable, oneOf, shape, uuid } = benchWire

const usedCheck: WireCheck = (value) => count(value) && (value as number) <= LOOK_SESSION_CAP
const cadenceCheck: WireCheck = (value) =>
  value === 0 ||
  (count(value) && (value as number) >= CADENCE_MIN_S && (value as number) <= CADENCE_MAX_S)
/** A key the server defaults to None: absent or null reads null. */
const orNone =
  (check: WireCheck): WireCheck =>
  (value) =>
    value === undefined || nullable(check)(value)

/** Every key of the server's `SessionLooksOut`, in its order. */
const looksShape = shape({
  used: usedCheck,
  cap: count,
  cadence_s: cadenceCheck,
  test_running: flag,
  in_flight: orNone(uuid),
  watching: orNone(uuid),
  watching_until: orNone(instant),
  last_at: orNone(instant),
  note: orNone(oneOf(...NOTES))
})

const orNull = <T>(value: unknown): T | null => (value ?? null) as T | null

/** The session's looks; null when it carries none. A value that does not decode throws. */
export function decodeSessionLooks(raw: unknown): SessionLooks | null {
  if (raw === undefined || raw === null) return null
  if (!isRecord(raw) || !looksShape(raw)) throw new Error('Invalid session looks.')
  return {
    used: raw.used as number,
    cap: raw.cap as number,
    cadenceS: raw.cadence_s as number,
    testRunning: raw.test_running as boolean,
    inFlight: orNull<string>(raw.in_flight),
    watching: orNull<string>(raw.watching),
    watchingUntil: orNull<string>(raw.watching_until),
    lastAt: orNull<string>(raw.last_at),
    note: orNull<LookNote>(raw.note)
  }
}

/** The session's model calls per known kind (another kind is dropped); a bad count throws. */
export function decodeModelCalls(raw: unknown): Record<string, number> {
  if (raw === undefined || raw === null) return {}
  if (!isRecord(raw)) throw new Error('Invalid session model calls.')
  const entries = Object.entries(raw)
  if (!entries.every(([, value]) => count(value))) throw new Error('Invalid session model calls.')
  return Object.fromEntries(entries.filter(([kind]) => CALL_KINDS.has(kind))) as Record<
    string,
    number
  >
}

/** `watch` while a watch reads the part before its end, `look` while a look reads it, else null. */
export function lookingAt(
  looks: SessionLooks | null,
  partId: string,
  now: Date
): 'watch' | 'look' | null {
  if (looks === null) return null
  const until = looks.watchingUntil === null ? Number.NaN : Date.parse(looks.watchingUntil)
  if (looks.watching === partId && now.getTime() < until) return 'watch'
  return looks.inFlight === partId ? 'look' : null
}
