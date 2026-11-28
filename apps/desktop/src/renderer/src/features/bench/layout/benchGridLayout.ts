/**
 * The bench grid (live-bench.md §5 and Appendix B): one pure function from what is on the bench to
 * the windows, in slot order, packed into rows of six tracks. The page does not rearrange: every
 * window keeps its slot time, so adding a part puts its window at the end.
 */
import type {
  BenchPart,
  BenchSpan,
  BenchView,
  BenchWindowGroup,
  BenchWindowKind,
  BenchWindowSpec,
  DerivedWindow
} from '../benchScreen.types'

export interface BenchLayoutInput {
  /** The bench holds no item. An item that reaches no visible part still counts as one. */
  empty: boolean
  parts: readonly BenchPart[]
  /** The twin window's slot (`twin_at`); with none (or null) there is no twin window. */
  twinAt?: number | null
  derivedAt: Partial<Record<DerivedWindow, number>>
  liveLinks: number
  liveSessions: number
  rawChannels: number
  view: BenchView
}

const TRACKS = 6
/** The slot of a window that has none yet: after every slotted window. */
const UNSLOTTED = Number.POSITIVE_INFINITY
/** The name of the Actuators group of parts with no sub-assembly. */
const OTHER_GROUP = 'Other'
const DERIVED_ORDER: readonly DerivedWindow[] = ['topology', 'datacheck', 'raw']
const PART_KINDS: ReadonlySet<string> = new Set(['actuator', 'imu', 'scalar', 'camera', 'lidar'])
/** Two or more parts of one of these kinds make one group window of the second kind. */
const GROUPED: readonly (readonly ['actuator' | 'camera', 'actuators' | 'cameras'])[] = [
  ['actuator', 'actuators'],
  ['camera', 'cameras']
]

const BASE_SPAN: Record<BenchWindowKind, BenchSpan> = {
  imu: 2,
  scalar: 2,
  camera: 2,
  cameras: 4,
  lidar: 2,
  topology: 2,
  add: 2,
  scene: 3,
  twin: 3,
  actuator: 3,
  actuators: 3,
  datacheck: 3,
  raw: 4,
  run: 6
}

function spec(
  key: string,
  kind: BenchWindowKind,
  slotAt: number,
  partIds: string[] = []
): BenchWindowSpec {
  return { key, kind, base: BASE_SPAN[kind], span: BASE_SPAN[kind], partIds, slotAt }
}

function byAddedAt(a: BenchPart, b: BenchPart): number {
  return a.addedAt - b.addedAt
}

/** One group per sub-assembly in bench order; parts without one last, as `Other`. */
function actuatorGroups(parts: readonly BenchPart[]): BenchWindowGroup[] {
  const groups = new Map<string | null, BenchWindowGroup>()
  for (const p of parts) {
    const id = p.view.subassembly?.id ?? null
    const group = groups.get(id) ?? {
      id,
      name: p.view.subassembly?.name ?? OTHER_GROUP,
      partIds: []
    }
    groups.set(id, { ...group, partIds: [...group.partIds, p.partId] })
  }
  const other = groups.get(null)
  const named = [...groups.values()].filter((g) => g.id !== null)
  return other ? [...named, other] : named
}

type ShownPart = BenchPart & { kind: Extract<BenchWindowKind, BenchPart['kind']> }

/** Every part kind has its window (camera and lidar since P5); a part of another kind has none. */
const isShown = (p: BenchPart): p is ShownPart => PART_KINDS.has(p.kind)

/** The group window of `members` (two or more, in bench order); actuators carry their groups. */
function groupWindow(
  kind: 'actuators' | 'cameras',
  members: readonly ShownPart[]
): BenchWindowSpec {
  const ids = members.map((p) => p.partId)
  const group = spec(kind, kind, members[0].addedAt, ids)
  return kind === 'actuators' ? { ...group, groups: actuatorGroups(members) } : group
}

function partWindows(parts: readonly BenchPart[]): BenchWindowSpec[] {
  const shown = parts.filter(isShown).sort(byAddedAt)
  const grouped = GROUPED.filter(([kind]) => shown.filter((p) => p.kind === kind).length >= 2)
  const groupedKinds = new Set<string>(grouped.map(([kind]) => kind))
  const singles = shown.filter((p) => !groupedKinds.has(p.kind))
  const windows = singles.map((p) => spec(`part:${p.partId}`, p.kind, p.addedAt, [p.partId]))
  const groups = grouped.map(([kind, group]) =>
    groupWindow(
      group,
      shown.filter((p) => p.kind === kind)
    )
  )
  return [...windows, ...groups]
}

function derivedWindows(input: BenchLayoutInput): BenchWindowSpec[] {
  const live: Record<DerivedWindow, boolean> = {
    topology: input.liveLinks > 0,
    datacheck: input.liveSessions > 0,
    raw: input.rawChannels > 0
  }
  return DERIVED_ORDER.filter((kind) => live[kind]).map((kind) =>
    spec(kind, kind, input.derivedAt[kind] ?? UNSLOTTED)
  )
}

/**
 * Slot order, ties by key; windows with no slot yet keep the order they were given in. The one
 * exception to the key tie-break: the twin sorts first at equal slot time (live-bench.md §5).
 */
function bySlot(a: BenchWindowSpec, b: BenchWindowSpec): number {
  const aOpen = a.slotAt === UNSLOTTED
  const bOpen = b.slotAt === UNSLOTTED
  if (aOpen || bOpen) return Number(aOpen) - Number(bOpen)
  if (a.slotAt !== b.slotAt) return a.slotAt - b.slotAt
  if (a.kind === 'twin' || b.kind === 'twin')
    return Number(b.kind === 'twin') - Number(a.kind === 'twin')
  if (a.key === b.key) return 0
  return a.key < b.key ? -1 : 1
}

function toSpan(n: number): BenchSpan {
  return n === 2 || n === 3 || n === 4 ? n : 6
}

/** A closed row: one track to each base-2 window while tracks are left, the rest to its last. */
function widenRow(row: readonly BenchWindowSpec[]): BenchWindowSpec[] {
  let left = TRACKS - row.reduce((sum, w) => sum + w.base, 0)
  const widened = row.map((w) => {
    if (w.base !== 2 || left <= 0) return w
    left -= 1
    return { ...w, span: toSpan(w.base + 1) }
  })
  if (left <= 0) return widened
  const last = widened[widened.length - 1]
  return [...widened.slice(0, -1), { ...last, span: toSpan(last.span + left) }]
}

/** Rows of six in order: a window that does not fit closes the row. The add tile's row stays. */
function pack(windows: readonly BenchWindowSpec[]): BenchWindowSpec[] {
  const rows: BenchWindowSpec[][] = [[]]
  let used = 0
  for (const w of windows) {
    if (used + w.base > TRACKS && used > 0) {
      rows.push([])
      used = 0
    }
    rows[rows.length - 1].push(w)
    used += w.base
  }
  const last = rows.length - 1
  return rows.flatMap((row, i) => (i === last ? row : widenRow(row)))
}

/** One twin window per bench, at its `twin_at`; no `scene` window is drawn (retired in P8). */
function twinWindows(twinAt: number | null | undefined): BenchWindowSpec[] {
  return typeof twinAt === 'number' ? [spec('twin', 'twin', twinAt)] : []
}

export function layoutBenchWindows(input: BenchLayoutInput): BenchWindowSpec[] {
  const twin = twinWindows(input.twinAt)
  const ordered = [...partWindows(input.parts), ...twin, ...derivedWindows(input)].sort(bySlot)
  // The whole-bench button is the empty bench only: items that reach no visible part keep the
  // small add tile (they are listed in the picker).
  if (input.empty && ordered.length === 0) {
    return [{ ...spec('add', 'add', UNSLOTTED), base: 6, span: 6, empty: true }]
  }
  return pack([...ordered, spec('add', 'add', UNSLOTTED)])
}
