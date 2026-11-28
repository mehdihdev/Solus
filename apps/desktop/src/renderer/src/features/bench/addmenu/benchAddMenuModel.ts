/**
 * The add menu's rows (live-bench.md §7). Pure: the part views (the screen's one read, already cut
 * to what the person can see by the server), the bench model, recent runs and a clock in; groups
 * of rows out. The Hardware page's client rule is not run here: the server applied it (bench-
 * sessions.md §13), so the menu and the picker can never disagree. Nothing here detects anything.
 */
import { statusLabel, type PartStatus } from '../../hardware/partStatus'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchItem, PartView, PartViewStatus } from '../benchScreen.types'
import type { BenchItemInput } from '../layout/benchLayoutStore'
import { deriveWindowKind } from '../layout/benchWindowKind'
import {
  CT_PORT_PREFIX,
  partBinding,
  robotStreamedCamera,
  type CamerasHereAnswer
} from '../media/cameraTie'
import type { CameraPresence } from './useBenchAddSources'
import type { RunSummary } from '../runs/runsApi'
import { sessionChipLabel } from '../sessionsbar/benchSessionChips'
import type { CadNodeRow } from '../twin/twin.types'
import { TWIN_COPY } from '../twin/twinCopy.constants'
import { inPartOrder } from '../windows/benchNameOrder'

/** Past sessions the Recordings group lists, newest first. */
export const ADD_MENU_RECENT_RUNS = 5
/** Names a robot's sub-line spells out before `and N more`. */
const SUB_LINE_NAMES = 3
const CONNECTED: ReadonlySet<string> = new Set(['connected', 'streaming'])
/** Best first: a robot reads as its most connected part. */
const BEST_FIRST: readonly PartViewStatus['kind'][] = [
  'connected',
  'streaming',
  'identifying',
  'last_seen',
  'not_connected'
]

export type AddMenuGroupKey = 'inGraph' | 'notInGraph' | 'workspace' | 'recordings'

/** One part of a robot, or the robot row itself (without its parts). */
export interface AddMenuPartRow {
  key: string
  name: string
  model: string | null
  /** The status words, first letter lower-cased: `connected`, `last seen 2 days ago`. */
  status: string
  connected: boolean
  onBench: boolean
  /** What `Add` adds; null: no button (not connected, or already on the bench). */
  add: BenchItemInput | null
}

export interface AddMenuHardwareRow extends AddMenuPartRow {
  type: 'hardware'
  /** A robot's part rows by name in natural order; empty for a lone part or a plain connection. */
  parts: AddMenuPartRow[]
  /** `Pick single parts: elbow, wrist_cam, lidar and 4 more`; null with no part rows. */
  partsLine: string | null
}

/** A CAD node of the bench's CAD read (P8): `Add` puts a `cad` item (its twin) on the bench. */
export interface AddMenuCadRow {
  type: 'cad'
  /** The CAD node's id. */
  key: string
  title: string
  /** `assembly` or `part`. */
  sub: string
  onBench: boolean
  add: BenchItemInput | null
}

/** `Simulation scenes and tests` (P9): `[Open]` goes to the Workspace's Simulation node. It lists
 *  no scene and no test; they are added from that node. */
export interface AddMenuSimRow {
  type: 'sim'
  key: 'sim'
  title: string
  sub: string
  /** The button's word. */
  open: string
}

/** `MCAP file or ROS bag` (P6): `[Open]` opens the system file picker the screen holds. */
export interface AddMenuFileRow {
  type: 'file'
  key: 'file'
  title: string
  sub: string
  /** The button's word. */
  open: string
}

export interface AddMenuRunRow {
  type: 'run'
  key: string
  label: string
  run: RunSummary
}

export type AddMenuRow =
  | AddMenuHardwareRow
  | AddMenuCadRow
  | AddMenuSimRow
  | AddMenuFileRow
  | AddMenuRunRow

export interface AddMenuGroup {
  key: AddMenuGroupKey
  /** Sentence case; CSS upper-cases it, so a screen reader reads words. */
  title: string
  rows: AddMenuRow[]
}

export interface AddMenuInput {
  views: readonly PartView[]
  items: readonly BenchItem[]
  runs: readonly RunSummary[]
  now: number
  query?: string
  /** This computer's cameras, read once per open; a boolean is P5's `any`; absent: none. */
  cameraHere?: boolean | CameraPresence
  /** The CAD read's rows (`GET /bench/cad-nodes`), already searched by the server with the
   *  menu's words; absent: none. */
  cadNodes?: readonly CadNodeRow[]
  /** The part views were read and the newest read did not fail; absent reads false (the
   *  untied cameras line waits for it: before, every camera would read as untied). */
  viewsRead?: boolean
}

export interface AddMenuModel {
  /** Only groups with at least one row. */
  groups: AddMenuGroup[]
  /** The last row, outside every group. */
  onboard: string
  /** P5C: `N cameras … not tied to a part you can see.` above `onboard`, or null. */
  untied: string | null
}

/** The part views route's cut (`MAX_VIEW_PARTS`): a list this long may have been cut. */
export const CT_VIEWS_CAP = 256

/** A view's own `uvc:` binding (`device_keys[0]`), or null; a view with no key list has none. */
function ownBinding(view: PartView): string | null {
  const binding = Array.isArray(view.device_keys) ? partBinding(view) : null
  return binding?.kind === 'ok' ? binding.binding : null
}
/** The views' own bindings, in order (the menu asks the first `CT_BINDINGS_MAX`). */
export const ownBindings = (views: readonly PartView[]): string[] =>
  views.flatMap((view) => ownBinding(view) ?? [])
const claimed = (answer: CamerasHereAnswer, i: number): boolean =>
  answer.ok && i >= 0 && answer.cameras.some((camera) => camera.claims.includes(i))

/** A camera part's words and whether Add shows: by its own camera when its binding was asked and
 *  answered, else P5's video-input check. */
function cameraWords(view: PartView, presence: CameraPresence): [string, boolean] {
  const { menu } = BENCH_COPY
  const { any, answer, bindings } = presence
  const binding = ownBinding(view)
  const i = binding === null ? -1 : bindings.indexOf(binding)
  if (answer === null || !answer.ok || i < 0)
    return [any ? menu.cameraHere : menu.noCameraHere, any]
  if (!claimed(answer, i)) return [menu.partCameraAbsent, false]
  const atPort = bindings[i].startsWith(CT_PORT_PREFIX)
  return [atPort ? menu.partCameraAtPort : menu.partCameraHere, true]
}

/** The cameras no asked binding claims, less the port-bound parts no camera answers (their camera
 *  may have moved port); null unless every visible binding was asked and the list was not cut. */
function untiedLine(
  views: readonly PartView[],
  { answer, bindings }: CameraPresence
): string | null {
  if (answer === null || !answer.ok || views.length >= CT_VIEWS_CAP) return null
  const visible = [...new Set(ownBindings(views))]
  if (!visible.every((b) => bindings.includes(b))) return null
  const lost = (b: string): boolean => !claimed(answer, bindings.indexOf(b))
  const moved = visible.filter((b) => b.startsWith(CT_PORT_PREFIX) && lost(b)).length
  const n = Math.max(0, answer.unclaimed - moved)
  return n >= 1 ? BENCH_COPY.menu.camerasUntied(n) : null
}

const presenceOf = (given: AddMenuInput['cameraHere']): CameraPresence =>
  typeof given === 'object' ? given : { any: given ?? false, answer: null, bindings: [] }

interface OnBench {
  whole: ReadonlySet<string>
  picked: ReadonlyMap<string, ReadonlySet<string>>
  parts: ReadonlySet<string>
  cad: ReadonlySet<string>
}

interface Placed {
  row: AddMenuHardwareRow
  inGraph: boolean
}

function onBenchOf(items: readonly BenchItem[]): OnBench {
  const robots = items.filter((i) => i.kind === 'robot')
  return {
    whole: new Set(robots.filter((i) => i.part_ids === undefined).map((i) => i.id)),
    picked: new Map(robots.map((i) => [i.id, new Set(i.part_ids ?? [])])),
    parts: new Set(items.filter((i) => i.kind === 'part').map((i) => i.id)),
    cad: new Set(items.filter((i) => i.kind === 'cad').map((i) => i.id))
  }
}

const partOnBench = (has: OnBench, view: PartView): boolean =>
  has.parts.has(view.entity_id) ||
  has.whole.has(view.root_id) ||
  (has.picked.get(view.root_id)?.has(view.entity_id) ?? false)

const lowerFirst = (text: string): string => text.charAt(0).toLowerCase() + text.slice(1)

function toPartStatus(status: PartViewStatus): PartStatus {
  if (status.kind !== 'last_seen') return { kind: status.kind }
  return status.at === null ? { kind: 'not_connected' } : { kind: 'last_seen', at: status.at }
}

const words = (status: PartViewStatus, now: number): string =>
  lowerFirst(statusLabel(toPartStatus(status), now))

const bestStatus = (views: readonly PartView[]): PartViewStatus =>
  views
    .map((v) => v.status)
    .reduce((a, b) => (BEST_FIRST.indexOf(b.kind) < BEST_FIRST.indexOf(a.kind) ? b : a))

function baseRow(
  key: string,
  name: string,
  status: PartViewStatus,
  now: number
): Omit<AddMenuPartRow, 'onBench' | 'add' | 'model'> {
  return { key, name, status: words(status, now), connected: CONNECTED.has(status.kind) }
}

const offer = (
  row: { connected: boolean },
  onBench: boolean,
  add: BenchItemInput
): BenchItemInput | null => (row.connected && !onBench ? add : null)

/** What the rows are read against: the bench, the clock and this computer's cameras. */
interface RowContext {
  has: OnBench
  now: number
  cameras: CameraPresence
}

/** A part's words. Presence never sees a camera: its row reads this computer's cameras (its own
 *  camera when the answer says, else P5's video-input check). A camera its robot streams (a
 *  robot computer's) reads its part view's status, as every part of that robot does. */
function viewBase(view: PartView, ctx: RowContext): ReturnType<typeof baseRow> {
  if (deriveWindowKind(view.channels) !== 'camera' || robotStreamedCamera(view))
    return baseRow(view.entity_id, view.name, view.status, ctx.now)
  const [status, connected] = cameraWords(view, ctx.cameras)
  return { key: view.entity_id, name: view.name, status, connected }
}

function partRow(view: PartView, ctx: RowContext): AddMenuPartRow {
  const base = viewBase(view, ctx)
  const onBench = partOnBench(ctx.has, view)
  const add = { id: view.root_id, kind: 'robot' as const, part_ids: [view.entity_id] }
  return { ...base, model: view.model, onBench, add: offer(base, onBench, add) }
}

/** A lone part (adds a `part` item) or a plain connection (adds its `robot` item). */
function singleRow(view: PartView, ctx: RowContext): AddMenuHardwareRow {
  const { has } = ctx
  const base = viewBase(view, ctx)
  const onBench = view.plain ? has.whole.has(view.entity_id) : has.parts.has(view.entity_id)
  const add: BenchItemInput = { id: view.entity_id, kind: view.plain ? 'robot' : 'part' }
  const row = { ...base, model: view.model, onBench, add: offer(base, onBench, add) }
  return { type: 'hardware', ...row, parts: [], partsLine: null }
}

function partsLine(views: readonly PartView[]): string {
  const names = views.map((v) => v.name)
  const more = Math.max(0, names.length - SUB_LINE_NAMES)
  return BENCH_COPY.menu.pickParts(names.slice(0, SUB_LINE_NAMES), more)
}

function robotRow(views: readonly PartView[], ctx: RowContext): AddMenuHardwareRow {
  const head = views[0]
  const base = baseRow(head.root_id, head.robot_name ?? head.name, bestStatus(views), ctx.now)
  const onBench = ctx.has.whole.has(head.root_id)
  const add: BenchItemInput = { id: head.root_id, kind: 'robot' }
  const ordered = inPartOrder(
    views,
    (v) => v.name,
    (v) => v.entity_id
  )
  const parts = ordered.map((v) => partRow(v, ctx))
  const row = { ...base, model: null, onBench, add: offer(base, onBench, add) }
  return { type: 'hardware', ...row, parts, partsLine: partsLine(ordered) }
}

function byRoot(views: readonly PartView[]): PartView[][] {
  const roots = new Map<string, PartView[]>()
  for (const view of views) roots.set(view.root_id, [...(roots.get(view.root_id) ?? []), view])
  return [...roots.values()]
}

const hit = (text: string | null, query: string): boolean =>
  text !== null && text.toLowerCase().includes(query)

const viewHit = (view: PartView, query: string): boolean =>
  hit(view.name, query) || hit(view.model, query) || hit(view.robot_name, query)

function placeRoot(views: readonly PartView[], ctx: RowContext): Placed {
  const head = views[0]
  const single = head.plain || head.robot_id === null
  const row = single ? singleRow(head, ctx) : robotRow(views, ctx)
  return { row, inGraph: head.robot_in_graph ?? head.in_graph }
}

function hardwareRows(input: AddMenuInput, query: string): Placed[] {
  const ctx: RowContext = {
    has: onBenchOf(input.items),
    now: input.now,
    cameras: presenceOf(input.cameraHere)
  }
  const placed = byRoot(input.views)
    .filter((views) => query === '' || views.some((v) => viewHit(v, query)))
    .map((views) => placeRoot(views, ctx))
  // Connected first; the sort is stable, so the server's order holds inside each half.
  return [...placed].sort((a, b) => Number(b.row.connected) - Number(a.row.connected))
}

/** What tells a row apart from the read's other rows of its name: nothing when the name is its
 *  own; else its source when the sources differ; else its place among them (`2 of 6`), in the
 *  read's order (by name, then id: stable from read to read). */
function cadTell(node: CadNodeRow, nodes: readonly CadNodeRow[]): string | null {
  const same = nodes.filter((other) => other.name === node.name)
  if (same.length < 2) return null
  const sources = new Set(same.map((other) => other.sourceName))
  if (node.sourceName !== '' && sources.size === same.length) return node.sourceName
  return BENCH_COPY.menu.cadOf(same.indexOf(node) + 1, same.length)
}

function cadRow(
  node: CadNodeRow,
  nodes: readonly CadNodeRow[],
  onBench: ReadonlySet<string>
): AddMenuCadRow {
  const on = onBench.has(node.id)
  const add: BenchItemInput = { id: node.id, kind: 'cad' }
  const tell = cadTell(node, nodes)
  const kind = TWIN_COPY.menuRow(node.kind)
  const sub = tell === null ? kind : `${kind} · ${tell}`
  return { type: 'cad', key: node.id, title: node.name, sub, onBench: on, add: on ? null : add }
}

/** The CAD rows first (the server already searched them with `q`), then the Simulation row. */
function workspaceRows(input: AddMenuInput, query: string): AddMenuRow[] {
  const onBench = onBenchOf(input.items).cad
  const nodes = input.cadNodes ?? []
  const cad = nodes.map((node) => cadRow(node, nodes, onBench))
  const sim: AddMenuSimRow = { type: 'sim', key: 'sim', ...BENCH_COPY.menu.sim }
  return query === '' || hit(sim.title, query) ? [...cad, sim] : cad
}

const startedAt = (run: RunSummary): number => {
  const ms = Date.parse(run.started_at)
  return Number.isFinite(ms) ? ms : 0
}

function recordingRows(runs: readonly RunSummary[], now: number, query: string): AddMenuRow[] {
  const past: AddMenuRow[] = runs
    .filter((run) => run.status !== 'running')
    .map((run) => ({ run, label: sessionChipLabel(run, now) }))
    .filter(({ run, label }) => query === '' || hit(label, query) || hit(run.name, query))
    .sort((a, b) => startedAt(b.run) - startedAt(a.run))
    .slice(0, ADD_MENU_RECENT_RUNS)
    .map(({ run, label }) => ({ type: 'run', key: run.id, label, run }))
  const file: AddMenuFileRow = { type: 'file', key: 'file', ...BENCH_COPY.recording.menuRow }
  return query === '' || hit(file.title, query) ? [...past, file] : past
}

/** The add menu: the four groups that have rows, then `Onboard new hardware`. */
export function buildAddMenu(input: AddMenuInput): AddMenuModel {
  const query = (input.query ?? '').trim().toLowerCase()
  const hardware = hardwareRows(input, query)
  const pick = (inGraph: boolean): AddMenuRow[] =>
    hardware.filter((p) => p.inGraph === inGraph).map((p) => p.row)
  const titles = BENCH_COPY.menu.groups
  const groups: AddMenuGroup[] = [
    { key: 'inGraph', title: titles.inGraph, rows: pick(true) },
    { key: 'notInGraph', title: titles.notInGraph, rows: pick(false) },
    { key: 'workspace', title: titles.workspace, rows: workspaceRows(input, query) },
    {
      key: 'recordings',
      title: titles.recordings,
      rows: recordingRows(input.runs, input.now, query)
    }
  ]
  return {
    groups: groups.filter((g) => g.rows.length > 0),
    onboard: BENCH_COPY.menu.onboard,
    untied: input.viewsRead === true ? untiedLine(input.views, presenceOf(input.cameraHere)) : null
  }
}
