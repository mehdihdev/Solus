/**
 * From the window model to the parts on the bench (live-bench.md §3, §4, Appendix A). Pure: the
 * part views are the one status source; nothing here compares a value or detects anything.
 */
import type { BenchSession } from '../../../lib/api/resources'
import type { PartStatus } from '../../hardware/partStatus'
import { BENCH_COPY } from '../benchCopy.constants'
import type {
  BenchItem,
  BenchLayoutV1,
  BenchPart,
  PartView,
  PartViewStatus
} from '../benchScreen.types'
import type { HeldSignals } from '../data/benchPartSignals'
import { TWIN_COPY } from '../twin/twinCopy.constants'
import { deriveWindowKind } from './benchWindowKind'

/** Names shown in full before the label says `and N more`. */
const LABEL_NAMES = 2
/** Worst first: the ring of an item is its worst part's. */
const STATUS_RANK: readonly PartViewStatus['kind'][] = [
  'not_connected',
  'last_seen',
  'identifying',
  'streaming',
  'connected'
]
const CONNECTED: ReadonlySet<string> = new Set(['connected', 'streaming'])

export interface BenchBoard {
  parts: BenchPart[]
  /** Ids the person can no longer see: a part, a robot or a session with no view. */
  missing: string[]
}

export interface BenchItemStatus {
  status: PartStatus
  connected: number
  total: number
}

interface Reach {
  views: PartView[]
  missing: string[]
}

function pickViews(ids: readonly string[], views: readonly PartView[]): Reach {
  const wanted = new Set(ids)
  const found = views.filter((v) => wanted.has(v.entity_id))
  const seen = new Set(found.map((v) => v.entity_id))
  return { views: found, missing: ids.filter((id) => !seen.has(id)) }
}

function robotReach(item: BenchItem, views: readonly PartView[]): Reach {
  const own = views.filter((v) => v.root_id === item.id)
  if (item.part_ids) return pickViews(item.part_ids, own)
  return { views: own, missing: own.length === 0 ? [item.id] : [] }
}

function sessionReach(
  item: BenchItem,
  views: readonly PartView[],
  sessions: readonly BenchSession[]
): Reach {
  const session = sessions.find((s) => s.id === item.id)
  if (!session) return { views: [], missing: [item.id] }
  return pickViews(session.part_ids ?? [], views)
}

/** What one item reaches; `scene` and `cad` reach no part, and are kept (never missing). */
function reach(
  item: BenchItem,
  views: readonly PartView[],
  sessions: readonly BenchSession[]
): Reach {
  if (item.kind === 'robot') return robotReach(item, views)
  if (item.kind === 'part') return pickViews([item.id], views)
  if (item.kind === 'session') return sessionReach(item, views, sessions)
  return { views: [], missing: [] }
}

/** The part view's channels with the signals still held under its device keys, once by name. */
function kindOf(view: PartView, held: HeldSignals): BenchPart['kind'] {
  const named = new Set(view.channels.map((channel) => channel.name))
  const kept = [...new Set(view.device_keys.flatMap((key) => held(key)))].filter(
    (name) => !named.has(name)
  )
  return deriveWindowKind([...view.channels, ...kept.map((name) => ({ name }))])
}

function toPart(item: BenchItem, view: PartView, held: HeldSignals): BenchPart {
  return {
    partId: view.entity_id,
    itemId: item.id,
    addedAt: item.added_at,
    view,
    kind: kindOf(view, held)
  }
}

const NOTHING_HELD: HeldSignals = () => []

/** Every part once, with the older `addedAt`; then in added order, each item's in view order.
 * `held` (the ring's signals per device; none by default) keeps a part's window kind while the
 * ring holds the signals a part view no longer lists (its session ended). */
export function benchParts(
  model: Pick<BenchLayoutV1, 'items'>,
  views: readonly PartView[],
  sessions: readonly BenchSession[],
  held: HeldSignals = NOTHING_HELD
): BenchBoard {
  const byId = new Map<string, BenchPart>()
  const missing = new Set<string>()
  for (const item of model.items) {
    const found = reach(item, views, sessions)
    found.missing.forEach((id) => missing.add(id))
    for (const view of found.views) {
      const known = byId.get(view.entity_id)
      if (!known || item.added_at < known.addedAt)
        byId.set(view.entity_id, toPart(item, view, held))
    }
  }
  const parts = [...byId.values()].sort((a, b) => a.addedAt - b.addedAt)
  return { parts, missing: [...missing] }
}

function robotName(item: BenchItem, views: readonly PartView[]): string | null {
  const own = views.filter((v) => v.root_id === item.id)
  if (own.length === 0) return null
  const name = own[0].robot_name ?? own[0].name
  const groups = new Set(own.map((v) => v.subassembly?.id ?? null))
  return groups.size >= 2 ? BENCH_COPY.picker.wholeRobot(name) : name
}

function sessionName(item: BenchItem, sessions: readonly BenchSession[]): string[] {
  const session = sessions.find((s) => s.id === item.id)
  return session ? [session.subject?.name ?? session.label] : []
}

/** A CAD node's name from the twin read; the twin's meta word until the read names it. */
export function cadItemName(item: BenchItem, cadNames: ReadonlyMap<string, string>): string {
  return cadNames.get(item.id) ?? TWIN_COPY.metaUnknown
}

const NO_CAD_NAMES: ReadonlyMap<string, string> = new Map()

function itemNames(
  item: BenchItem,
  views: readonly PartView[],
  sessions: readonly BenchSession[],
  cadNames: ReadonlyMap<string, string>
): string[] {
  if (item.kind === 'robot' && !item.part_ids) {
    const name = robotName(item, views)
    return name === null ? [] : [name]
  }
  if (item.kind === 'session') return sessionName(item, sessions)
  if (item.kind === 'scene') return [BENCH_COPY.window.titles.scene]
  if (item.kind === 'cad') return [cadItemName(item, cadNames)]
  return reach(item, views, sessions).views.map((v) => v.name)
}

/**
 * The picker label: `imu`, `elbow and imu`, `elbow, imu and 2 more`, `Rover`, `Rover (whole robot)`.
 * `cadNames` (the twin read's CAD node names) names each `cad` item.
 */
export function benchLabel(
  model: Pick<BenchLayoutV1, 'items'>,
  views: readonly PartView[],
  sessions: readonly BenchSession[] = [],
  cadNames: ReadonlyMap<string, string> = NO_CAD_NAMES
): string {
  const names = [...new Set(model.items.flatMap((i) => itemNames(i, views, sessions, cadNames)))]
  if (names.length <= LABEL_NAMES) return BENCH_COPY.picker.label(names)
  return BENCH_COPY.picker.label(names.slice(0, LABEL_NAMES), names.length - LABEL_NAMES)
}

function reaches(item: BenchItem, part: BenchPart): boolean {
  if (part.itemId === item.id) return true
  if (item.kind === 'part') return part.partId === item.id
  if (item.kind !== 'robot' || part.view.root_id !== item.id) return false
  return item.part_ids === undefined || item.part_ids.includes(part.partId)
}

function toPartStatus(status: PartViewStatus): PartStatus {
  if (status.kind !== 'last_seen') return { kind: status.kind }
  return status.at === null ? { kind: 'not_connected' } : { kind: 'last_seen', at: status.at }
}

/** The item's ring is its worst part's; `connected` counts parts that are connected or streaming. */
export function itemStatus(item: BenchItem, parts: readonly BenchPart[]): BenchItemStatus {
  const own = parts.filter((p) => reaches(item, p)).map((p) => p.view.status)
  if (own.length === 0) return { status: { kind: 'not_connected' }, connected: 0, total: 0 }
  const rank = (s: PartViewStatus): number => STATUS_RANK.indexOf(s.kind)
  const worst = own.reduce((a, b) => (rank(b) < rank(a) ? b : a))
  const connected = own.filter((s) => CONNECTED.has(s.kind)).length
  return { status: toPartStatus(worst), connected, total: own.length }
}
