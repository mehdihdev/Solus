// The Simulation anchor (SOLUSDEV-330 P9, spec 1.12; workspace-navigation.md): one client-only
// node a project, beside the account anchors. Its id reuses the account prefix, so the
// selection, move and group-position gates hold for it unchanged; its type routes it to its own
// panel. Its domain is the client sentinel `'integration'` (outside DOMAINS): toSharedFocus
// drops it, so it never enters a focus path, and its id never reaches PUT /workspace-layout
// (liveEntityIds stays the real snapshot's).
import type { Entity, Relation } from '../../lib/api/resources'

export const SIMULATION_ANCHOR_PREFIX = 'account:simulation:'
export const SIMULATION_ANCHOR_TYPE = 'simulation_anchor'

export function simulationAnchorId(projectId: string): string {
  return `${SIMULATION_ANCHOR_PREFIX}${projectId}`
}

export function isSimulationAnchor(id: string): boolean {
  return id.startsWith(SIMULATION_ANCHOR_PREFIX)
}

function anchorEntity(projectId: string): Entity {
  return {
    id: simulationAnchorId(projectId),
    type: SIMULATION_ANCHOR_TYPE,
    domain: 'integration',
    name: 'Simulation',
    source_key: null,
    project_id: projectId,
    properties: {}
  }
}

/** The graph with the project's anchor appended (no relation); as it is without a project. */
export function withSimulationAnchor<T extends { entities: Entity[]; relations: Relation[] }>(
  graph: T,
  projectId: string | null
): T {
  if (!projectId) return graph
  return { ...graph, entities: [...graph.entities, anchorEntity(projectId)] }
}

// One flag, not state: a request outlives the screen that made it (the bench's add menu) and is
// read once by the next Workspace mount.
let pending = false

/** Ask the next Workspace mount to select the Simulation node. */
export function requestSimulationNode(): void {
  pending = true
}

/** True once after a request: the caller selects the anchor. */
export function takeSimulationNodeRequest(): boolean {
  const requested = pending
  pending = false
  return requested
}
