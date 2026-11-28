// SOLUSDEV-330 lint lane L2: which entity is a CAD node and its header label, moved out of
// `CadNodePanel.tsx` so the component file exports components only (the hook re-exports them).
import { describe, expect, it } from 'vitest'
import type { Entity } from '../../../lib/api/resources'
import { cadNodeLabel, isCadNode } from './cadNodeKind'

const cnkNode = (over: Partial<Entity> = {}): Entity => ({
  id: 'grip',
  type: 'part',
  domain: 'mechanical',
  name: 'Gripper',
  source_key: 'cad:grip',
  source_id: 's1',
  origin: 'connector',
  properties: { is_assembly: false },
  ...over
})

describe('cadNodeKind', () => {
  it('takes a connector-written mechanical part with a source as a CAD node', () => {
    expect(isCadNode(cnkNode())).toBe(true)
    expect(isCadNode(cnkNode({ origin: 'manual' }))).toBe(false)
    expect(isCadNode(cnkNode({ source_id: null }))).toBe(false)
  })

  it('labels a part, and an assembly by its flag', () => {
    expect(cadNodeLabel(cnkNode())).toBe('CAD · PART')
    expect(cadNodeLabel(cnkNode({ properties: { is_assembly: true } }))).toBe('CAD · ASSEMBLY')
  })
})
