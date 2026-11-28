/**
 * The Data check window's chips and lines (live-bench.md §6, "Data check"). Pure: every chip comes
 * from the session's checks read, its links and the open findings on the bench. Nothing here reads
 * a sample or holds one against a bound: the server judged, the bench words what it said.
 */
import type { Finding } from '../../../lib/api/findings'
import type { SolMode } from '../../../store/settingsStore'
import { BENCH_COPY } from '../benchCopy.constants'
import type { SessionLink, WindowKind } from '../benchScreen.types'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'

export type ChipLook = 'met' | 'unchecked' | 'problem'

export interface DataCheckChip {
  key: 'rate' | 'drops' | 'units' | 'reference'
  look: ChipLook
  /** The chip's words; null for a problem chip that shows only its finding's tag. */
  label: string | null
  /** The open finding the chip stands for, else null. */
  findingId: string | null
}

/** The rules whose open finding or unmet need keeps the rate from reading steady. */
const RATE_RULES: ReadonlySet<string> = new Set(['rate_drift', 'stream_gap'])
const COPY = BENCH_COPY.datacheck
/** The Expert form of an unmet need: the rule, then what it lacks. */
const TERSE_SEP = ' · no '

const chip = (
  key: DataCheckChip['key'],
  look: ChipLook,
  label: string | null,
  findingId: string | null = null
): DataCheckChip => ({ key, look, label, findingId })

function rateChip(
  checks: readonly PartCheck[],
  findings: readonly Finding[],
  findingsKnown: boolean
): DataCheckChip {
  const finding = findings.find((f) => f.status === 'open' && RATE_RULES.has(f.rule_id))
  if (finding) return chip('rate', 'problem', null, finding.id)
  const referenced = checks.some((c) => c.references.some((r) => r.slot === 'rate'))
  const unmet = checks.some((c) => c.unmet.some((n) => RATE_RULES.has(n.rule_id)))
  // `Rate steady` rests on no rate finding being open: only findings that were read say so.
  return findingsKnown && referenced && !unmet
    ? chip('rate', 'met', COPY.rateSteady)
    : chip('rate', 'unchecked', COPY.rateNotChecked)
}

function dropsChip(links: readonly SessionLink[]): DataCheckChip {
  const counts = links.map((link) => link.dropped)
  const known = counts.filter((n): n is number => n !== null)
  const total = known.reduce((sum, n) => sum + n, 0)
  if (total > 0) return chip('drops', 'problem', COPY.dropped(total))
  if (links.length === 0 || known.length < counts.length)
    return chip('drops', 'unchecked', COPY.dropsUnknown)
  return chip('drops', 'met', COPY.noDrops)
}

function unitsChip(checks: readonly PartCheck[]): DataCheckChip | null {
  const channels = checks.flatMap((c) => c.channels)
  if (channels.length === 0) return null
  const missing = channels.filter((channel) => !channel.unit).length
  return missing > 0
    ? chip('units', 'problem', COPY.unitMissing(missing))
    : chip('units', 'met', COPY.unitsKnown)
}

function referenceChip(checks: readonly PartCheck[]): DataCheckChip | null {
  return checks.some((c) => c.references.length === 0)
    ? chip('reference', 'unchecked', COPY.noReference)
    : null
}

/**
 * The chips in the design's order: rate, drops, units, then the missing reference.
 * `findingsKnown` is false while the findings read is pending or failed.
 */
export function dataCheckChips(
  checks: readonly PartCheck[],
  links: readonly SessionLink[],
  findings: readonly Finding[],
  findingsKnown = true
): DataCheckChip[] {
  return [
    rateChip(checks, findings, findingsKnown),
    dropsChip(links),
    unitsChip(checks),
    referenceChip(checks)
  ].filter((entry): entry is DataCheckChip => entry !== null)
}

/** True when some part has a reference to be judged against. */
export function anyReference(checks: readonly PartCheck[]): boolean {
  return checks.some((c) => c.references.length > 0)
}

/** What a need lacks, as the Expert form names it. */
function lacking(need: UnmetNeed): string {
  if (need.kind === 'channel') return `${need.name} channel`
  if (need.kind === 'relation') return `${need.name} relation`
  return need.name
}

/** The server marks a name with paired backticks (`velocity_max`); the bench draws it plain. */
const withoutBackticks = (text: string): string => text.replace(/`([^`]*)`/g, '$1')

const needLine = (need: UnmetNeed, mode: SolMode): string =>
  withoutBackticks(mode === 'Expert' ? `${need.rule_id}${TERSE_SEP}${lacking(need)}` : need.text)

/** Every unmet need of every part, once each: Guide the need's sentence, Expert the terse form. */
export function unmetLines(checks: readonly PartCheck[], mode: SolMode): string[] {
  return [...new Set(checks.flatMap((c) => c.unmet.map((need) => needLine(need, mode))))]
}

/** The kinds that have a set-aside line, in the order one wins over the other. */
const SET_ASIDE_LINES: readonly (readonly [WindowKind, string])[] = [
  ['camera', COPY.setAsideCamera],
  ['lidar', COPY.setAsideLidar]
]

/**
 * The Data check's one quiet line for the rules the server set aside (decision 33): the camera
 * line when a camera part had any, else the lidar line when a lidar part had, else null. A part's
 * kind is its derived window kind; a part not in `kinds` counts as none.
 */
export function setAsideLine(
  checks: readonly PartCheck[],
  kinds: ReadonlyMap<string, WindowKind>
): string | null {
  const aside = new Set(
    checks.filter((c) => (c.set_aside ?? 0) > 0).map((c) => kinds.get(c.part_id))
  )
  return SET_ASIDE_LINES.find(([kind]) => aside.has(kind))?.[1] ?? null
}
