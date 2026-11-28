/**
 * A window's words about its signal (live-bench.md §6, "State line", "Source words", "Limits
 * line"). Every line is drawn from the session's checks read, the part view's bounds and the open
 * findings: whether a bound exists and which source set it. No function here takes a sample
 * value, so nothing here can compare a value with a bound (ground rule: the bench detects nothing).
 */
import type { Finding } from '../../../lib/api/findings'
import { BENCH_COPY } from '../benchCopy.constants'
import type { PartSignal, PartViewBound } from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import { RING_STALE_MS } from '../data/benchSampleRing'
import { channelQuantity } from '../layout/benchWindowKind'
import { compareNames } from './benchNameOrder'

/** How recent a part's data is: nothing yet, fresh, or stopped `ms` ago (the window greys). */
export type Freshness = { kind: 'none' } | { kind: 'fresh' } | { kind: 'stale'; ms: number }

const CHECKED_SLOTS = new Set(['limit', 'warn'])
const LIMIT_SLOT_RANK: Readonly<Record<string, number>> = { limit: 0, warn: 1 }
const UNIT_SYMBOLS: Readonly<Record<string, string>> = {
  deg: '°',
  'deg/s': '°/s',
  degC: '°C',
  'degC/s': '°C/s'
}
/** A number and a unit written out in a server's headline: `42.13 degC`, `20.01 deg`. */
const HEADLINE_UNIT = /(\d) ?(degC\/s|degC|deg\/s|deg)(?![\w/])/g
/** The limits line's order: the position limits, then the rated values; the rest by name. */
const LIMIT_ORDER: readonly string[] = ['position', 'current', 'voltage', 'temperature']
const ATTACHED_UNITS = new Set(['°'])
const AMOUNT_DIGITS = 3

type BandSource = keyof typeof BENCH_COPY.bounds.band
type PhraseQuantity = Exclude<keyof typeof BENCH_COPY.bounds.phrase, 'other'>

export function freshnessOf(lastArrival: number | null, now: number): Freshness {
  if (lastArrival === null) return { kind: 'none' }
  const ms = now - lastArrival
  return ms > RING_STALE_MS ? { kind: 'stale', ms } : { kind: 'fresh' }
}

/**
 * The evidence keys by which a server rule with no `channel` key names a quantity (the range
 * rules write `position`, `commanded`, `current_a`, `temperature`, `voltage` or `quantity`).
 */
const QUANTITY_KEYS: ReadonlyMap<string, readonly string[]> = new Map([
  ['position', ['position', 'commanded']],
  ['current', ['current_a']],
  ['temperature', ['temperature']],
  ['voltage', ['voltage']]
])

type Evidence = Finding['evidence']

const namesAChannel = (evidence: Evidence): boolean =>
  Object.hasOwn(evidence, 'channel') || Object.hasOwn(evidence, 'channels')

const namesQuantity = (evidence: Evidence, quantity: string): boolean =>
  evidence.quantity === quantity ||
  (QUANTITY_KEYS.get(quantity) ?? []).some((key) => Object.hasOwn(evidence, key))

/** Neither a channel nor a quantity: the finding cannot be placed on one signal. */
const unplaced = ({ evidence }: Finding): boolean =>
  !namesAChannel(evidence) &&
  typeof evidence.quantity !== 'string' &&
  ![...QUANTITY_KEYS.keys()].some((quantity) => namesQuantity(evidence, quantity))

/**
 * A finding names a channel through its evidence's `channel` or `channels`; with neither key,
 * through the channel's quantity (see QUANTITY_KEYS).
 */
export function findingNamesChannel(finding: Finding, channel: string): boolean {
  const { evidence } = finding
  if (!namesAChannel(evidence)) return namesQuantity(evidence, channelQuantity(channel))
  const { channel: one, channels: many } = evidence
  if (one === channel) return true
  return Array.isArray(many) && many.includes(channel)
}

const spacedSymbol = (symbol: string): string =>
  ATTACHED_UNITS.has(symbol) ? symbol : ` ${symbol}`

/** A finding's headline as the bench draws it: one line, its units as symbols (`42.13 °C`). */
const oneLine = (text: string): string =>
  text
    .replace(/\s+/g, ' ')
    .trim()
    .replace(HEADLINE_UNIT, (_match, digit: string, unit: string) =>
      UNIT_SYMBOLS[unit] ? `${digit}${spacedSymbol(UNIT_SYMBOLS[unit])}` : _match
    )

/** The bound applies to this channel: its own row, or a row of its quantity with no channel. */
const boundsSignal = (bound: PartViewBound, signal: string): boolean =>
  bound.channel === signal || (bound.channel === null && bound.quantity === channelQuantity(signal))

/** A `limit` or `warn` reference counts only when a server rule compares the value with it. */
function checkJudges(check: PartCheck | undefined, signal: string): boolean {
  if (!check) return false
  const quantity = channelQuantity(signal)
  const referenced = check.references.some(
    (ref) =>
      CHECKED_SLOTS.has(ref.slot) &&
      ref.judged &&
      (ref.channel === signal || (ref.channel === null && ref.quantity === quantity))
  )
  const unmet = check.unmet.some(
    (need) => need.kind === 'channel' && (need.name === signal || need.name === quantity)
  )
  const dropped = [...check.dropped.off_unit, ...check.dropped.future].includes(signal)
  return referenced && !unmet && !dropped
}

/**
 * The one state line of a shown signal (live-bench.md §6). `findingsKnown` is false while the
 * findings read is pending or failed: then nothing reads `in range`.
 */
export function stateLine(
  signal: PartSignal,
  bounds: readonly PartViewBound[],
  check: PartCheck | undefined,
  findings: readonly Finding[],
  freshness: Freshness,
  findingsKnown = true
): string {
  const named = findings.find((finding) => findingNamesChannel(finding, signal.signal))
  if (named) return oneLine(named.headline)
  const quantity = channelQuantity(signal.signal)
  if (freshness.kind === 'none') return BENCH_COPY.state.noDataYet(quantity)
  if (freshness.kind === 'stale') return BENCH_COPY.state.lastData(quantity, freshness.ms)
  if (!bounds.some((bound) => boundsSignal(bound, signal.signal)))
    return BENCH_COPY.state.noLimit(quantity)
  if (!findingsKnown || !checkJudges(check, signal.signal))
    return BENCH_COPY.state.notChecked(quantity)
  // Never `in range` beside an open finding that cannot be placed on a signal.
  const floor = findings.find(unplaced)
  return floor ? oneLine(floor.headline) : BENCH_COPY.state.inRange(quantity)
}

/** A unit as the bench writes it: `°`, `°/s`, else the unit itself; null with none. */
export function unitSymbol(unit: string | null): string | null {
  return unit === null || unit === '' ? null : (UNIT_SYMBOLS[unit] ?? unit)
}

/** `-90°`, `1.2 A`, `0.4 °/s`; a number with no unit stands alone. */
export function formatAmount(value: number, unit: string | null): string {
  const number = String(Number(value.toFixed(AMOUNT_DIGITS)))
  const symbol = unitSymbol(unit)
  return symbol === null ? number : `${number}${spacedSymbol(symbol)}`
}

const isPhraseQuantity = (quantity: string): quantity is PhraseQuantity =>
  quantity in BENCH_COPY.bounds.phrase && quantity !== 'other'

/** A rated value needs only `hi`; a range needs both ends. */
const RATED = new Set(['current', 'temperature'])

const boundQuantity = (bound: PartViewBound): string =>
  bound.quantity ?? (bound.channel ? channelQuantity(bound.channel) : '')

const amountOrNull = (value: number | null, unit: string | null): string | null =>
  value === null ? null : formatAmount(value, unit)

/** The phrase of one limit, or null when it lacks the values its phrase needs. */
function phraseOf(bound: PartViewBound): string | null {
  const quantity = boundQuantity(bound)
  const lo = amountOrNull(bound.lo, bound.unit) ?? (RATED.has(quantity) ? '' : null)
  const hi = amountOrNull(bound.hi, bound.unit)
  if (hi === null || lo === null) return null
  if (isPhraseQuantity(quantity)) return BENCH_COPY.bounds.phrase[quantity](lo, hi)
  return BENCH_COPY.bounds.phrase.other(lo, hi, quantity)
}

/** One limit per quantity (or channel), the `limit` slot before the `warn` one. */
function limitPerQuantity(limits: readonly PartViewBound[]): PartViewBound[] {
  const chosen = new Map<string, PartViewBound>()
  for (const bound of limits) {
    const key = bound.channel ?? bound.quantity ?? ''
    const held = chosen.get(key)
    const rank = (b: PartViewBound): number => LIMIT_SLOT_RANK[b.slot] ?? Number.MAX_SAFE_INTEGER
    if (!held || rank(bound) < rank(held)) chosen.set(key, bound)
  }
  return [...chosen.values()]
}

const limitRank = (quantity: string): number => {
  const at = LIMIT_ORDER.indexOf(quantity)
  return at < 0 ? LIMIT_ORDER.length : at
}

function byLimitOrder(a: PartViewBound, b: PartViewBound): number {
  const [x, y] = [boundQuantity(a), boundQuantity(b)]
  return limitRank(x) - limitRank(y) || compareNames(x, y)
}

const upperFirst = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1)

/**
 * `Limits -90° to 90°, rated current 1.2 A. Source: datasheet.`: the position limits first, then
 * current, voltage, temperature and the rest by name, one capital at the start (`Rated current …`
 * with no position limit); null with nothing to say.
 */
export function limitsLine(limits: readonly PartViewBound[]): string | null {
  const phrases = limitPerQuantity(limits)
    .sort(byLimitOrder)
    .flatMap((bound) => {
      const phrase = phraseOf(bound)
      return phrase === null ? [] : [{ phrase, source: bound.source }]
    })
  return phrases.length === 0 ? null : upperFirst(BENCH_COPY.bounds.limits(phrases))
}

/** The expected band drawn under a channel: its own measured band, else its quantity's. */
export function bandFor(bands: readonly PartViewBound[], signal: string): PartViewBound | null {
  const nominal = bands.filter((band) => band.slot === 'nominal')
  return (
    nominal.find((band) => band.channel === signal) ??
    nominal.find((band) => boundsSignal(band, signal)) ??
    null
  )
}

/** `expected band from the datasheet`; null with no band or a source with no words. */
export function bandLine(band: PartViewBound | null): string | null {
  if (!band || !(band.source in BENCH_COPY.bounds.band)) return null
  return BENCH_COPY.bounds.band[band.source as BandSource]
}
