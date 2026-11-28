/**
 * The Digital twin's body states (SOLUSDEV-330 P8, live-bench.md §6 "Digital twin"). Pure: the
 * twin read, the bench's own data (the parts on the bench and their newest points, the header
 * chip's findings) and a clock in; one state per body, the roots a robot-level finding outlines
 * and the legend out. Finding over live over design only; a live body that stops streaming stays
 * live, dimmed, and never turns grey. The server answers only links, bindings and meshes.
 */
import type { Finding } from '../../../lib/api/findings'
import { TWIN_COPY } from './twinCopy.constants'
import type { Twin, TwinBinding, TwinBody } from './twin.types'

/** A body's data younger than this is live (spec 1.2 `LIVE_FRESH_SECONDS`). */
const LIVE_FRESH_MS = 10_000
const MS_PER_SECOND = 1000
const SECONDS_PER_MINUTE = 60
const SECONDS_PER_HOUR = 3600
const COMMANDED_POSITION = 'commanded_position'

export type TwinBodyState = 'finding' | 'live' | 'design'
export type TwinLegendKey = keyof typeof TWIN_COPY.legend

/** One point of a part's channel, as the bench's ring holds its newest. */
export interface TwinPoint {
  /** Date.parse(timestamp), ms. */
  t: number
  v: number
  unit: string | null
}

/** A part on the bench: the newest point of each of its channels, by channel name. */
export interface TwinPartData {
  points: ReadonlyMap<string, TwinPoint>
}

export type TwinFinding = Pick<Finding, 'id' | 'subjects' | 'robot_id'>

export interface TwinStateInput {
  twin: Twin
  /** The parts on the bench, by part id. */
  parts: ReadonlyMap<string, TwinPartData>
  /** The header chip's set (`findingsOnBench`). */
  findings: readonly TwinFinding[]
  /** Part ids the viewer may not read: such a body reads `design only`, never a name. */
  hiddenParts?: ReadonlySet<string>
  /** The bench clock, ms. */
  now: number
}

export interface TwinBodyView {
  cadNodeId: string
  state: TwinBodyState
  /** Live, but its newest point is 10 s old or more (or it has none yet). */
  dimmed: boolean
  label: string | null
  findingIds: readonly string[]
  /** A `<role>.commanded_position` point exists for the body's bound joint. */
  ghost: boolean
}

export interface TwinStates {
  bodies: ReadonlyMap<string, TwinBodyView>
  /** Roots a finding with no part subject outlines. */
  outlinedRoots: readonly string[]
  /** Only the states present, in `TWIN_COPY.legend`'s order. */
  legend: readonly TwinLegendKey[]
}

/** `elbow.position` gives `elbow.commanded_position`. */
export function commandedChannel(channel: string): string {
  return `${channel.slice(0, channel.lastIndexOf('.') + 1)}${COMMANDED_POSITION}`
}

/** `4 s`, `3 min`, `2 h` (the bench's duration words). */
function ageWords(ms: number): string {
  const s = Number.isFinite(ms) && ms > 0 ? Math.floor(ms / MS_PER_SECOND) : 0
  if (s < SECONDS_PER_MINUTE) return `${s} s`
  if (s < SECONDS_PER_HOUR) return `${Math.floor(s / SECONDS_PER_MINUTE)} min`
  return `${Math.floor(s / SECONDS_PER_HOUR)} h`
}

function newestAt(part: TwinPartData): number | null {
  let newest: number | null = null
  for (const { t } of part.points.values())
    if (Number.isFinite(t) && (newest === null || t > newest)) newest = t
  return newest
}

function hasGhost(binding: TwinBinding | undefined, part: TwinPartData | undefined): boolean {
  if (!binding || !part || binding.status !== 'bound' || !binding.channel) return false
  return part.points.has(commandedChannel(binding.channel))
}

type BaseView = Pick<TwinBodyView, 'state' | 'dimmed' | 'label'>

function liveView(name: string, part: TwinPartData, now: number): BaseView {
  const at = newestAt(part)
  if (at === null) return { state: 'live', dimmed: true, label: null }
  const age = now - at
  return {
    state: 'live',
    dimmed: age >= LIVE_FRESH_MS,
    label: TWIN_COPY.lastData(name, ageWords(age))
  }
}

function baseView(body: TwinBody, input: TwinStateInput): BaseView {
  const partId = body.linkedPartId
  const hidden = body.name === '' || (partId !== null && (input.hiddenParts?.has(partId) ?? false))
  if (hidden) return { state: 'design', dimmed: false, label: TWIN_COPY.hiddenBody }
  if (partId === null)
    return { state: 'design', dimmed: false, label: TWIN_COPY.designOnly(body.name) }
  const part = input.parts.get(partId)
  if (!part) return { state: 'design', dimmed: false, label: TWIN_COPY.notOnBench(body.name) }
  return liveView(body.name, part, input.now)
}

function bodyView(body: TwinBody, input: TwinStateInput, binding?: TwinBinding): TwinBodyView {
  const partId = body.linkedPartId
  const findingIds =
    partId === null || input.hiddenParts?.has(partId)
      ? []
      : input.findings.filter((f) => f.subjects.includes(partId)).map((f) => f.id)
  const base = baseView(body, input)
  const part = partId === null ? undefined : input.parts.get(partId)
  return {
    cadNodeId: body.cadNodeId,
    ...base,
    state: findingIds.length > 0 ? 'finding' : base.state,
    findingIds,
    ghost: base.state === 'live' && hasGhost(binding, part)
  }
}

/** The roots a finding naming no part of the twin or the bench outlines, by its robot. */
function outlined(twin: Twin, input: TwinStateInput): string[] {
  const partIds = new Set([
    ...input.parts.keys(),
    ...twin.bodies.flatMap((b) => (b.linkedPartId === null ? [] : [b.linkedPartId]))
  ])
  const robots = new Set(
    input.findings
      .filter((f) => f.robot_id && !f.subjects.some((subject) => partIds.has(subject)))
      .map((f) => f.robot_id)
  )
  return twin.roots
    .filter((root) => root.robotId !== null && robots.has(root.robotId))
    .map((r) => r.id)
}

function legendOf(
  views: readonly TwinBodyView[],
  outlinedRoots: readonly string[]
): TwinLegendKey[] {
  const present = new Set<TwinLegendKey>(views.map((v) => v.state))
  if (outlinedRoots.length > 0) present.add('finding')
  if (views.some((v) => v.ghost)) present.add('expected')
  return (Object.keys(TWIN_COPY.legend) as TwinLegendKey[]).filter((key) => present.has(key))
}

/** The joint's child and every body under it in the mate tree (a cycle stops a chain). */
export function movingBodies(twin: Twin, jointId: string): Set<string> {
  const child = twin.joints.find((j) => j.id === jointId)?.childBody
  const parentOf = new Map(twin.bodies.map((b) => [b.cadNodeId, b.parentBody]))
  const reaches = (id: string | null, seen: Set<string>): boolean =>
    id !== null &&
    !seen.has(id) &&
    (id === child || reaches(parentOf.get(id) ?? null, seen.add(id)))
  return new Set(twin.bodies.map((b) => b.cadNodeId).filter((id) => reaches(id, new Set())))
}

/** The ghost's joints (a commanded bound part's) and the bodies they move. */
export function twinGhost(
  twin: Twin,
  states: TwinStates
): { joints: Set<string>; shown: Set<string> } {
  const joints = new Set(
    twin.bindings.flatMap((b) =>
      b.jointId && states.bodies.get(b.cadNodeId)?.ghost ? [b.jointId] : []
    )
  )
  return { joints, shown: new Set([...joints].flatMap((joint) => [...movingBodies(twin, joint)])) }
}

export function twinBodyStates(input: TwinStateInput): TwinStates {
  const byNode = new Map(input.twin.bindings.map((b) => [b.cadNodeId, b]))
  const views = input.twin.bodies.map((body) => bodyView(body, input, byNode.get(body.cadNodeId)))
  const outlinedRoots = outlined(input.twin, input)
  return {
    bodies: new Map(views.map((view) => [view.cadNodeId, view])),
    outlinedRoots,
    legend: legendOf(views, outlinedRoots)
  }
}
