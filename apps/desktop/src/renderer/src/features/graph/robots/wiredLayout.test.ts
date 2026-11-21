// SOLUSDEV-326 P4 (Design B1): where each node of a robot sits when it is drawn as wired.
import { expect, it } from 'vitest'
import type { HardwareTopology, HardwareTopologyNode } from '../../../lib/api/hardwareTopology'
import type { Entity, Relation } from '../../../lib/api/resources'
import { designLinks, wiredColumns, wiredLayout } from './wiredLayout'

type Kind = HardwareTopologyNode['brain_kind']
const brain = (id: string, brain_kind: Kind = null): HardwareTopologyNode => ({
  id,
  name: id,
  role: 'brain',
  brain_kind
})
const bus = (id: string): HardwareTopologyNode => ({ id, name: id, role: 'bus' })
const part = (id: string): HardwareTopologyNode => ({ id, name: id, role: 'part' })
const wired = (
  roots: string[],
  nodes: HardwareTopologyNode[],
  edges: [string, string][]
): HardwareTopology => ({
  robot_id: 'robot',
  roots,
  nodes,
  edges: edges.map(([source, target]) => ({ id: `${source}-${target}`, source, target }))
})
const at = (layout: ReturnType<typeof wiredLayout>, id: string) =>
  layout.nodes.find((node) => node.id === id)

// The design's robot: a laptop driving two USB endpoints, and a robot computer with two buses.
const design = wired(
  ['host', 'pi'],
  [
    brain('host', 'host'),
    bus('hostUsb'),
    brain('ch343'),
    bus('servo'),
    part('pan'),
    part('lift'),
    brain('nano', 'mcu'),
    bus('serial'),
    part('sensors'),
    brain('pi', 'onboard'),
    bus('i2c'),
    part('imu'),
    bus('piUsb'),
    part('cam')
  ],
  [
    ['host', 'hostUsb'],
    ['hostUsb', 'ch343'],
    ['ch343', 'servo'],
    ['servo', 'pan'],
    ['servo', 'lift'],
    ['hostUsb', 'nano'],
    ['nano', 'serial'],
    ['serial', 'sensors'],
    ['pi', 'i2c'],
    ['i2c', 'imu'],
    ['pi', 'piUsb'],
    ['piUsb', 'cam']
  ]
)

it('puts robot, brains, endpoints and buses, and parts in four columns', () => {
  expect(Object.fromEntries(wiredColumns(design))).toEqual({
    host: 1,
    pi: 1,
    ch343: 2,
    nano: 2,
    i2c: 2,
    piUsb: 2,
    pan: 3,
    lift: 3,
    sensors: 3,
    imu: 3,
    cam: 3
  })
  const layout = wiredLayout(design, 'Rover arm')
  expect(layout.nodes).toHaveLength(12)
  for (const node of layout.nodes) expect(node.x).toBe(node.column * 196)
  expect(at(layout, 'robot')).toMatchObject({ name: 'Rover arm', column: 0, x: 0, node: null })
  expect(layout.width).toBe(758)
})

it('draws a line from each parent of a part on two brains', () => {
  const layout = wiredLayout(
    wired(
      ['a', 'b'],
      [brain('a', 'mcu'), bus('wire'), brain('b', 'mcu'), part('shared')],
      [
        ['a', 'wire'],
        ['wire', 'shared'],
        ['b', 'shared']
      ]
    ),
    'r'
  )
  const lines = layout.paths.filter((path) => path.to === 'shared')
  expect(lines.map((path) => path.from).sort()).toEqual(['b', 'wire'])
  expect(layout.nodes.filter((node) => node.id === 'shared')).toHaveLength(1)
})

it('runs a part on a bus that also feeds a brain straight from that brain', () => {
  const layout = wiredLayout(
    wired(
      ['pi'],
      [brain('pi', 'onboard'), bus('usb'), brain('mcu', 'mcu'), part('cam')],
      [
        ['pi', 'usb'],
        ['usb', 'mcu'],
        ['usb', 'cam']
      ]
    ),
    'r'
  )
  expect(at(layout, 'usb')).toBeUndefined()
  expect(layout.paths.find((path) => path.to === 'cam')?.d).toMatch(/^M366 \S+ H379 V\S+ H588$/)
})

it('hangs an unwired part off the robot', () => {
  const layout = wiredLayout(
    wired(['nano', 'loose'], [brain('nano', 'mcu'), part('loose')], []),
    'r'
  )
  expect(layout.paths.find((path) => path.to === 'loose')).toMatchObject({ from: 'robot' })
  expect(layout.paths.find((path) => path.to === 'loose')?.d).toMatch(/^M170 /)
})

it('stacks siblings 52 apart and centres a parent on its children', () => {
  const layout = wiredLayout(
    wired(
      ['nano', 'pi'],
      [
        brain('nano', 'mcu'),
        bus('serial'),
        part('s10'),
        part('s2'),
        part('s1'),
        brain('pi', 'onboard'),
        part('cam')
      ],
      [
        ['nano', 'serial'],
        ['serial', 's10'],
        ['serial', 's2'],
        ['serial', 's1'],
        ['pi', 'cam']
      ]
    ),
    'r'
  )
  // Names sort as people read them: s1, s2, s10.
  expect(['s1', 's2', 's10'].map((id) => at(layout, id)?.y)).toEqual([0, 52, 104])
  expect(at(layout, 'serial')?.y).toBe(52)
  expect(at(layout, 'nano')?.y).toBe(52)
  // 20 after each group that closes: the bus's, then its brain's.
  expect(at(layout, 'cam')?.y).toBe(196)
  expect(at(layout, 'pi')?.y).toBe(196)
  expect(at(layout, 'robot')?.y).toBe(124)
  expect(layout.height).toBe(236)
  expect(layout.paths.find((path) => path.to === 's1')?.d).toBe('M562 72 H575 V20 H588')
})

it('without a host attach, the endpoint is the brain and its bus is drawn', () => {
  const columns = wiredColumns(
    wired(
      ['nano'],
      [brain('nano', 'mcu'), bus('serial'), part('sensors')],
      [
        ['nano', 'serial'],
        ['serial', 'sensors']
      ]
    )
  )
  expect(Object.fromEntries(columns)).toEqual({ nano: 1, serial: 2, sensors: 3 })
})

it('survives a topology that loops', () => {
  const layout = wiredLayout(
    wired(
      [],
      [brain('a', 'mcu'), brain('b', 'mcu'), part('p')],
      [
        ['a', 'b'],
        ['b', 'a'],
        ['b', 'p']
      ]
    ),
    'r'
  )
  expect(layout.nodes.map((node) => node.id).sort()).toEqual(['a', 'b', 'p', 'robot'])
})

it('names each CAD, code or schematic node linked to the robot or one of its nodes', () => {
  const entity = (id: string, domain: string, over: Partial<Entity> = {}): Entity => ({
    id,
    name: id,
    type: 'part',
    domain,
    source_key: id,
    ...over
  })
  const link = (from: string, to: string, type: string): Relation => ({
    id: `${from}-${to}-${type}`,
    type,
    from_entity_id: from,
    to_entity_id: to
  })
  const cad = entity('cad', 'mechanical')
  const code = entity('code', 'code')
  const entities = [
    entity('robot', 'project'),
    entity('pan', 'project'),
    entity('lift', 'project'),
    cad,
    code,
    entity('held', 'mechanical'),
    entity('finding', 'mechanical', { type: 'finding' }),
    entity('hidden', 'electrical', { properties: { in_graph: false } }),
    entity('note', 'project'),
    entity('elsewhere', 'electrical'),
    entity('stranger', 'project')
  ]
  const links = designLinks(new Set(['robot', 'pan', 'lift']), entities, [
    link('pan', 'cad', 'same_as'),
    link('code', 'pan', 'commands'),
    link('code', 'lift', 'commands'),
    link('robot', 'held', 'contains'),
    link('held', 'pan', 'part_of'),
    link('pan', 'held', 'hardware_connected_to'),
    link('pan', 'finding', 'about'),
    link('pan', 'hidden', 'same_as'),
    link('pan', 'note', 'mentions'),
    link('stranger', 'elsewhere', 'same_as'),
    link('pan', 'lift', 'drives'),
    link('pan', 'gone', 'same_as')
  ])
  expect(links).toEqual([
    { entity: cad, words: 'CAD · same as · pan' },
    { entity: code, words: 'code · commands · 2 parts' }
  ])
})
