// The Simulation anchor (SOLUSDEV-330 P9, spec 1.12): one client-only node a project, under the
// account prefix so every anchor gate holds for it, never in a focus path.
import { beforeEach, describe, expect, it } from 'vitest'
import type { Entity, Relation } from '../../lib/api/resources'
import { toSharedFocus } from '../workspace/useSharedFocus'
import { isAccountAnchor } from './accountAnchors'
import {
  isSimulationAnchor,
  requestSimulationNode,
  SIMULATION_ANCHOR_PREFIX,
  SIMULATION_ANCHOR_TYPE,
  simulationAnchorId,
  takeSimulationNodeRequest,
  withSimulationAnchor
} from './simulationAnchor'

const part: Entity = {
  id: 'e1',
  type: 'part',
  domain: 'mechanical',
  name: 'elbow motor',
  source_key: 'onshape:e1'
}
const edge: Relation = { id: 'r1', type: 'contains', from_entity_id: 'e1', to_entity_id: 'e2' }

beforeEach(() => {
  takeSimulationNodeRequest()
})

describe('simulationAnchorId', () => {
  it('is the account prefix, then simulation, then the project id', () => {
    expect(SIMULATION_ANCHOR_PREFIX).toBe('account:simulation:')
    expect(simulationAnchorId('p1')).toBe('account:simulation:p1')
  })

  it('is an account anchor, so the selection, move and group gates hold for it', () => {
    expect(isAccountAnchor(simulationAnchorId('p1'))).toBe(true)
    expect(isSimulationAnchor(simulationAnchorId('p1'))).toBe(true)
    expect(isSimulationAnchor('account:c1')).toBe(false)
    expect(isSimulationAnchor('e1')).toBe(false)
  })
})

describe('withSimulationAnchor', () => {
  it('appends exactly one anchor entity and no relation', () => {
    const graph = { entities: [part], relations: [edge] }
    const merged = withSimulationAnchor(graph, 'p1')
    expect(merged.entities).toHaveLength(2)
    expect(merged.entities[0]).toBe(part)
    expect(merged.entities[1]).toEqual({
      id: 'account:simulation:p1',
      type: SIMULATION_ANCHOR_TYPE,
      domain: 'integration',
      name: 'Simulation',
      source_key: null,
      project_id: 'p1',
      properties: {}
    })
    expect(merged.relations).toEqual([edge])
  })

  it('keeps the graph as it is without a project', () => {
    const graph = { entities: [part], relations: [edge] }
    expect(withSimulationAnchor(graph, null)).toBe(graph)
  })

  it('never mutates the graph it is given', () => {
    const graph = { entities: [part], relations: [edge] }
    withSimulationAnchor(graph, 'p1')
    expect(graph.entities).toEqual([part])
  })

  it('keeps the other fields of the graph', () => {
    const graph = { entities: [part], relations: [], extra: 7 }
    expect(withSimulationAnchor(graph, 'p1').extra).toBe(7)
  })

  it('is never a shared focus (it never enters a focus path)', () => {
    const empty: { entities: Entity[]; relations: Relation[] } = { entities: [], relations: [] }
    const anchor = withSimulationAnchor(empty, 'p1').entities[0]
    expect(anchor.type).toBe('simulation_anchor')
    expect(toSharedFocus(anchor, 'p1')).toBeNull()
  })
})

describe('the one-shot select request', () => {
  it('answers true once after a request, then false', () => {
    expect(takeSimulationNodeRequest()).toBe(false)
    requestSimulationNode()
    expect(takeSimulationNodeRequest()).toBe(true)
    expect(takeSimulationNodeRequest()).toBe(false)
  })

  it('folds two requests into one', () => {
    requestSimulationNode()
    requestSimulationNode()
    expect(takeSimulationNodeRequest()).toBe(true)
    expect(takeSimulationNodeRequest()).toBe(false)
  })
})
