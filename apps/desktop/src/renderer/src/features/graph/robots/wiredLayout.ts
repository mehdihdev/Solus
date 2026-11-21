// SOLUSDEV-326 P4 (Design B1): a robot drawn as wired, from its topology read. Pure.
//
// Columns (x = column × 196):
//   0  the robot.
//   1  a brain with no brain above it: the host brain of a reviewed host attach, a robot
//      computer, or the endpoint itself when nothing sits above it.
//   2  a brain reached through another brain (an endpoint behind the host, a brain `via`
//      another), and a bus that feeds no brain and does not hang off a column-2 brain.
//   3  parts.
// A bus that feeds a brain (the wire between two brains, such as the host's USB) or hangs off a
// column-2 brain (an endpoint's own servo or serial bus) is not drawn: its lines pass through.
//
// Lines: a node's drawn parents are, for each edge into it, the source when that is drawn in a
// lower column, else that source's own drawn ancestors in a lower column; none means the robot.
// Every drawn parent gets a line, so a part on two brains has two.
//
// Rows: a tidy tree over each node's FIRST drawn parent, children sorted by name. A node with no
// children takes the next row (52 apart); a parent sits midway between its first and last child,
// and each group that closes leaves 20 more before the next.
//
// ponytail: a second parent's line can pass behind a node on the same row in a skipped column,
// and a brain three hops deep is drawn in column 2 with its line from the nearest drawn ancestor
// in a lower column. Route lines around nodes, or add columns, when a real robot shows either.
import type { HardwareTopology, HardwareTopologyNode } from '../../../lib/api/hardwareTopology'
import type { Entity, Relation } from '../../../lib/api/resources'
import { relationWords } from '../navigation/edgeSentence'
import { inGraph } from '../navigation/graphIndex'

export const WIRED_NODE = { width: 170, height: 40 } as const
const STEP = 196
const PITCH = 52
const GROUP_GAP = 20
const ELBOW = 13

type Column = 1 | 2 | 3

export interface WiredNode {
  id: string
  name: string
  column: 0 | Column
  x: number
  y: number
  /** Null for the robot itself. */
  node: HardwareTopologyNode | null
}
export interface WiredPath {
  from: string
  to: string
  d: string
}
export interface WiredLayout {
  nodes: WiredNode[]
  paths: WiredPath[]
  width: number
  height: number
}

interface Wiring {
  nodes: Map<string, HardwareTopologyNode>
  /** Node id → the nodes with an edge into it, in the read's order. */
  sources: Map<string, string[]>
  /** The nodes with an edge into a brain. */
  feedsBrain: Set<string>
}

function wiringOf(topology: HardwareTopology): Wiring {
  const nodes = new Map(topology.nodes.map((node) => [node.id, node]))
  const sources = new Map<string, string[]>()
  const feedsBrain = new Set<string>()
  for (const { source, target } of topology.edges) {
    if (source === target || !nodes.has(source) || !nodes.has(target)) continue
    sources.set(target, [...(sources.get(target) ?? []), source])
    if (nodes.get(target)?.role === 'brain') feedsBrain.add(source)
  }
  return { nodes, sources, feedsBrain }
}

/** Whether any node above `id` passes `test`; a loop is walked once. */
function hasAbove(wiring: Wiring, id: string, test: (id: string) => boolean): boolean {
  const seen = new Set([id])
  const queue = [...(wiring.sources.get(id) ?? [])]
  for (let next = queue.shift(); next !== undefined; next = queue.shift()) {
    if (seen.has(next)) continue
    if (test(next)) return true
    seen.add(next)
    queue.push(...(wiring.sources.get(next) ?? []))
  }
  return false
}

function columnsOf(wiring: Wiring): Map<string, Column> {
  const columns = new Map<string, Column>()
  const all = [...wiring.nodes.values()]
  const isBrain = (id: string): boolean => wiring.nodes.get(id)?.role === 'brain'
  for (const { id } of all.filter((node) => node.role === 'brain'))
    columns.set(id, hasAbove(wiring, id, isBrain) ? 2 : 1)
  for (const { id } of all.filter((node) => node.role === 'bus')) {
    const onEndpoint = (wiring.sources.get(id) ?? []).some(
      (source) => isBrain(source) && columns.get(source) === 2
    )
    if (!wiring.feedsBrain.has(id) && !onEndpoint) columns.set(id, 2)
  }
  for (const { id } of all.filter((node) => node.role !== 'brain' && node.role !== 'bus'))
    columns.set(id, 3)
  return columns
}

/** Which column each drawn node sits in; a node that is not drawn has no entry. */
export function wiredColumns(topology: HardwareTopology): Map<string, Column> {
  return columnsOf(wiringOf(topology))
}

function drawnParents(wiring: Wiring, columns: Map<string, Column>, id: string): string[] {
  const column = columns.get(id) ?? 3
  const found = new Set<string>()
  const seen = new Set([id])
  const walk = (at: string): void => {
    for (const source of wiring.sources.get(at) ?? []) {
      if (seen.has(source)) continue
      seen.add(source)
      if ((columns.get(source) ?? column) < column) found.add(source)
      else walk(source)
    }
  }
  walk(id)
  return [...found]
}

/** Parent id → the nodes whose first drawn parent it is, sorted by name as people read them. */
function firstChildren(
  parents: Map<string, string[]>,
  name: (id: string) => string
): Map<string, string[]> {
  const children = new Map<string, string[]>()
  for (const [id, [first]] of parents)
    if (first) children.set(first, [...(children.get(first) ?? []), id])
  for (const [parent, list] of children)
    children.set(
      parent,
      [...list].sort((a, b) => name(a).localeCompare(name(b), undefined, { numeric: true }))
    )
  return children
}

function rowsOf(children: Map<string, string[]>, root: string): Map<string, number> {
  const rows = new Map<string, number>()
  let cursor = 0
  const place = (id: string): number => {
    const placed = (children.get(id) ?? []).map(place)
    const y = placed.length ? ((placed[0] ?? 0) + (placed.at(-1) ?? 0)) / 2 : cursor
    cursor += placed.length ? GROUP_GAP : PITCH
    rows.set(id, y)
    return y
  }
  place(root)
  return rows
}

function elbow(parent: WiredNode | undefined, child: WiredNode | undefined): WiredPath[] {
  if (!parent || !child) return []
  const mid = WIRED_NODE.height / 2
  const right = parent.x + WIRED_NODE.width
  return [
    {
      from: parent.id,
      to: child.id,
      d: `M${right} ${parent.y + mid} H${right + ELBOW} V${child.y + mid} H${child.x}`
    }
  ]
}

export function wiredLayout(topology: HardwareTopology, robotName: string): WiredLayout {
  const wiring = wiringOf(topology)
  const columns = columnsOf(wiring)
  const robot = topology.robot_id
  const name = (id: string): string => wiring.nodes.get(id)?.name ?? ''
  const parents = new Map(
    [...columns.keys()].map((id) => {
      const drawn = drawnParents(wiring, columns, id)
      return [id, drawn.length ? drawn : [robot]] as const
    })
  )
  const rows = rowsOf(firstChildren(parents, name), robot)
  const nodes: WiredNode[] = [
    { id: robot, name: robotName, column: 0, x: 0, y: rows.get(robot) ?? 0, node: null },
    ...[...columns].map(([id, column]) => ({
      id,
      name: name(id),
      column,
      x: column * STEP,
      y: rows.get(id) ?? 0,
      node: wiring.nodes.get(id) ?? null
    }))
  ]
  const at = new Map(nodes.map((node) => [node.id, node]))
  return {
    nodes,
    paths: [...parents].flatMap(([id, list]) =>
      list.flatMap((parent) => elbow(at.get(parent), at.get(id)))
    ),
    width: 3 * STEP + WIRED_NODE.width,
    height: Math.max(...nodes.map((node) => node.y)) + WIRED_NODE.height
  }
}

// --- The design nodes the robot links to -------------------------------------------------

/** Structure and wiring are the diagram itself, never a link to a design node. */
const NOT_A_LINK = new Set([
  'contains',
  'part_of',
  'hardware_connected_to',
  'hardware_topology_member',
  'hardware_evidence_for'
])
const DESIGN = new Map([
  ['mechanical', 'CAD'],
  ['code', 'code'],
  ['electrical', 'schematic']
])

export interface DesignLink {
  entity: Entity
  /** "<CAD|code|schematic> · <relation> · <part name | N parts>". */
  words: string
}

function isDesign(entity: Entity | undefined): entity is Entity {
  return !!entity && inGraph(entity) && entity.type !== 'finding' && DESIGN.has(entity.domain)
}

/** The design node and the robot's node an edge joins, when it joins exactly one of each. */
function designEnds(
  relation: Relation,
  subjects: ReadonlySet<string>,
  byId: Map<string, Entity>
): { design: Entity; subject: string } | null {
  const fromRobot = subjects.has(relation.from_entity_id)
  if (NOT_A_LINK.has(relation.type) || fromRobot === subjects.has(relation.to_entity_id))
    return null
  const [subject, other] = fromRobot
    ? [relation.from_entity_id, relation.to_entity_id]
    : [relation.to_entity_id, relation.from_entity_id]
  const design = byId.get(other)
  return isDesign(design) ? { design, subject } : null
}

/** Each CAD, code or schematic node on the canvas that an edge joins to the robot or one of its
 *  nodes (`subjects`), once, with the first such edge's relation in words. */
export function designLinks(
  subjects: ReadonlySet<string>,
  entities: readonly Entity[],
  relations: readonly Relation[]
): DesignLink[] {
  const byId = new Map(entities.map((entity) => [entity.id, entity]))
  const found = new Map<string, { entity: Entity; type: string; linked: Set<string> }>()
  for (const relation of relations) {
    const ends = designEnds(relation, subjects, byId)
    if (!ends) continue
    const entry = found.get(ends.design.id) ?? {
      entity: ends.design,
      type: relation.type,
      linked: new Set<string>()
    }
    entry.linked.add(ends.subject)
    found.set(ends.design.id, entry)
  }
  return [...found.values()].map(({ entity, type, linked }) => {
    const [only] = linked
    const whom = linked.size === 1 ? (byId.get(only ?? '')?.name ?? 'part') : `${linked.size} parts`
    return {
      entity,
      words: [DESIGN.get(entity.domain), relationWords(type), whom].join(' · ')
    }
  })
}
