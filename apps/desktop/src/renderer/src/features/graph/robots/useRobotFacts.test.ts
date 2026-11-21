// SOLUSDEV-326 P4: what a robot's canvas card says, and which cards are live.
import { expect, it } from 'vitest'
import type { Entity, Relation } from '../../../lib/api/resources'
import { device } from '../../hardware/testing/fixtures'
import { robotFacts } from './useRobotFacts'

const entity = (id: string, type = 'part', over: Partial<Entity> = {}): Entity => ({
  id,
  name: id,
  type,
  domain: 'project',
  source_key: null,
  ...over
})
const holds = (from: string, to: string): Relation => ({
  id: `${from}-${to}`,
  type: 'contains',
  from_entity_id: from,
  to_entity_id: to
})
const none = { devices: [], left: [], streaming: [] }

it('makes a part live when its source key or a ref alias streamed, and its robot with it', () => {
  const entities = [
    entity('arm', 'physical_robot'),
    entity('idle', 'physical_robot'),
    entity('keyed', 'part', { source_key: 'feetech:A/1' }),
    entity('aliased', 'part', { properties: { ref_aliases: ['feetech:A/2', 7] } }),
    entity('quiet', 'part', { source_key: 'feetech:A/3' })
  ]
  const relations = [holds('arm', 'keyed'), holds('arm', 'aliased'), holds('idle', 'quiet')]
  const { live } = robotFacts({
    ...none,
    entities,
    relations,
    streaming: ['feetech:A/1', 'feetech:A/2']
  })
  expect([...live].sort()).toEqual(['aliased', 'arm', 'keyed'])
})

it('gives each robot in the graph its line: the parts it contains and its status', () => {
  const entities = [
    entity('arm', 'physical_robot'),
    entity('rover', 'physical_robot'),
    entity('imu', 'part', { properties: { device_ref: 'usb:a' } }),
    entity('motor'),
    entity('wheel')
  ]
  const relations = [holds('arm', 'imu'), holds('arm', 'motor'), holds('rover', 'wheel')]
  const { lines } = robotFacts({ ...none, entities, relations, devices: [device('usb:a')] })
  expect(lines.get('arm')).toBe('robot · 2 parts · connected')
  expect(lines.get('rover')).toBe('robot · 1 part · not connected')
  expect(lines.has('imu')).toBe(false)
})

it('gives hardware out of the graph no line', () => {
  const hidden = entity('arm', 'physical_robot', { properties: { in_graph: false } })
  expect(robotFacts({ ...none, entities: [hidden], relations: [] }).lines.size).toBe(0)
})

it('never makes a connector entity live, whatever its source key', () => {
  const synced = entity('repo', 'code_repo', { source_key: 'gh:1', source_id: 's1' })
  const { live } = robotFacts({ ...none, entities: [synced], relations: [], streaming: ['gh:1'] })
  expect(live.size).toBe(0)
})
