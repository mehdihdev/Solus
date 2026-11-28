// SOLUSDEV-330 P2-09: what the window model puts on the bench (live-bench.md §3, §4, Appendix A).
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type {
  BenchItem,
  BenchLayoutV1,
  PartView,
  PartViewGroup,
  PartViewStatus
} from '../benchScreen.types'
import { TWIN_COPY } from '../twin/twinCopy.constants'
import { benchLabel, benchParts, itemStatus } from './benchBoardModel'

const ROVER = 'rover'
const arm: PartViewGroup = { id: 'g-arm', name: 'Arm' }
const base: PartViewGroup = { id: 'g-base', name: 'Base' }
const connected: PartViewStatus = { kind: 'connected', at: null, session_id: 's1' }

const view = (id: string, extra: Partial<PartView> = {}): PartView => ({
  entity_id: id,
  name: id,
  model: null,
  root_id: ROVER,
  robot_id: ROVER,
  robot_name: 'Rover',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: connected,
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})

const lone = (id: string, extra: Partial<PartView> = {}): PartView =>
  view(id, { root_id: id, robot_id: null, robot_name: null, robot_in_graph: null, ...extra })

const item = (
  id: string,
  kind: BenchItem['kind'],
  addedAt: number,
  partIds?: string[]
): BenchItem =>
  partIds
    ? { id, kind, part_ids: partIds, via: 'menu', added_at: addedAt }
    : { id, kind, via: 'menu', added_at: addedAt }

const model = (...items: BenchItem[]): BenchLayoutV1 => ({
  version: 1,
  items,
  picks: {},
  adopted: []
})

const session = (id: string, extra: Partial<BenchSession> = {}): BenchSession => ({
  id,
  mode: 'sim',
  provider: 'scene',
  status: 'active',
  link: 'streaming',
  label: 'Scene run',
  created_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  ...extra
})

const views = [
  view('elbow', {
    channels: [
      {
        name: 'position',
        unit: 'deg',
        display: 'angle',
        range: null,
        role: 'primary',
        declared: true,
        live: true
      }
    ]
  }),
  view('imu', {
    channels: [
      {
        name: 'yaw',
        unit: 'deg',
        display: 'plot',
        range: null,
        role: null,
        declared: true,
        live: true
      }
    ]
  }),
  view('wrist')
]

describe('benchParts', () => {
  it('a robot item expands to its part views in part-view order, each with its window kind', () => {
    const { parts, missing } = benchParts(model(item(ROVER, 'robot', 5)), views, [])
    expect(parts.map((p) => [p.partId, p.itemId, p.addedAt, p.kind])).toEqual([
      ['elbow', ROVER, 5, 'actuator'],
      ['imu', ROVER, 5, 'imu'],
      ['wrist', ROVER, 5, 'scalar']
    ])
    expect(missing).toEqual([])
  })

  it('part_ids narrows a robot item', () => {
    const { parts } = benchParts(model(item(ROVER, 'robot', 5, ['wrist', 'elbow'])), views, [])
    expect(parts.map((p) => p.partId)).toEqual(['elbow', 'wrist'])
  })

  it('a plain row is the robot item one part', () => {
    const plain = lone('board', { plain: true, robot_id: 'board', robot_name: 'board' })
    const { parts } = benchParts(model(item('board', 'robot', 1)), [plain], [])
    expect(parts.map((p) => p.partId)).toEqual(['board'])
  })

  it('a session item expands to the session part_ids', () => {
    const sessions = [session('s9', { part_ids: ['imu', 'wrist'] })]
    const { parts } = benchParts(model(item('s9', 'session', 3)), views, sessions)
    expect(parts.map((p) => [p.partId, p.itemId])).toEqual([
      ['imu', 's9'],
      ['wrist', 's9']
    ])
  })

  it('a part with no view is left out of the windows and reported as unavailable', () => {
    const { parts, missing } = benchParts(
      model(
        item('gone', 'part', 1),
        item(ROVER, 'robot', 2, ['elbow', 'lost']),
        item('ghost', 'robot', 3)
      ),
      views,
      []
    )
    expect(parts.map((p) => p.partId)).toEqual(['elbow'])
    expect(missing).toEqual(['gone', 'lost', 'ghost'])
  })

  it('a session that is no longer visible is unavailable', () => {
    expect(benchParts(model(item('s0', 'session', 1)), views, []).missing).toEqual(['s0'])
  })

  it('a part reached by two items is listed once with the older addedAt', () => {
    const { parts } = benchParts(
      model(item(ROVER, 'robot', 20), item('imu', 'part', 10)),
      views,
      []
    )
    expect(parts.filter((p) => p.partId === 'imu')).toEqual([
      expect.objectContaining({ partId: 'imu', itemId: 'imu', addedAt: 10 })
    ])
    expect(parts.map((p) => p.partId)).toEqual(['imu', 'elbow', 'wrist'])
  })

  it('scene and cad items reach no part', () => {
    const { parts, missing } = benchParts(
      model(item('scene', 'scene', 1), item('c', 'cad', 2)),
      views,
      []
    )
    expect(parts).toEqual([])
    expect(missing).toEqual([])
  })
})

describe('benchParts: the window kind of a part while it is on the bench', () => {
  it('keeps a part’s window kind from the signals the ring still holds once its session ended', () => {
    // The session ended: the part view was read again without the live undeclared channels.
    const board = lone('board', { device_keys: ['usb/board'] })
    const limb = lone('arm', { device_keys: ['usb/arm'] })
    const held = (deviceId: string): readonly string[] =>
      ({
        'usb/board': ['imu.yaw', 'imu.accel_x'],
        'usb/arm': ['elbow.position', 'elbow.commanded_position']
      })[deviceId] ?? []
    const bench = model(item('board', 'part', 1), item('arm', 'part', 2))

    const kinds = (list = benchParts(bench, [board, limb], [], held).parts): string[] =>
      list.map((part) => part.kind)
    expect(kinds()).toEqual(['imu', 'actuator'])
    // With nothing held the same views are plain plots.
    expect(kinds(benchParts(bench, [board, limb], []).parts)).toEqual(['scalar', 'scalar'])
  })

  it('a held signal adds to the declared channels; it never takes a kind away', () => {
    const elbow = views[0]
    const { parts } = benchParts(model(item('elbow', 'part', 1)), [elbow], [], () => ['adc0'])
    expect(parts[0].kind).toBe('actuator')
  })
})

describe('benchLabel', () => {
  it('names one, two and more parts', () => {
    expect(benchLabel(model(item('imu', 'part', 1)), views)).toBe('imu')
    expect(benchLabel(model(item('elbow', 'part', 1), item('imu', 'part', 2)), views)).toBe(
      'elbow and imu'
    )
    const four = [...views, view('gripper')]
    const all = model(
      item('elbow', 'part', 1),
      item('imu', 'part', 2),
      item('wrist', 'part', 3),
      item('gripper', 'part', 4)
    )
    expect(benchLabel(all, four)).toBe('elbow, imu and 2 more')
  })

  it('names a whole robot, with (whole robot) when its parts sit in two or more sub-assemblies', () => {
    expect(benchLabel(model(item(ROVER, 'robot', 1)), views)).toBe('Rover')
    const split = [view('elbow', { subassembly: arm }), view('wheel', { subassembly: base })]
    expect(benchLabel(model(item(ROVER, 'robot', 1)), split)).toBe('Rover (whole robot)')
  })

  it('a robot with picked parts lists the parts', () => {
    expect(benchLabel(model(item(ROVER, 'robot', 1, ['elbow', 'imu'])), views)).toBe(
      'elbow and imu'
    )
  })

  it('an empty bench has no label, and an item with no view adds no name', () => {
    expect(benchLabel(model(), views)).toBe('')
    expect(benchLabel(model(item('gone', 'part', 1), item('imu', 'part', 2)), views)).toBe('imu')
  })

  it('a session item is named by its subject, a scene item by the scene title', () => {
    const sessions = [
      session('s9', { subject: { kind: 'scene', root_id: null, name: 'Arm scene', part_ids: [] } })
    ]
    const label = benchLabel(
      model(item('s9', 'session', 1), item('scene', 'scene', 2)),
      views,
      sessions
    )
    expect(label).toBe('Arm scene and Scene')
  })

  it('a cad item is named by the twin read, else by the twin meta word (SOLUSDEV-330 P8-13)', () => {
    const bench = model(item('imu', 'part', 1), item('c1', 'cad', 2), item('c2', 'cad', 3))
    const names = new Map([['c1', 'Arm assembly']])

    expect(benchLabel(bench, views, [], names)).toBe('imu, Arm assembly and 1 more')
    expect(benchLabel(model(item('c2', 'cad', 1)), views, [], names)).toBe(TWIN_COPY.metaUnknown)
    expect(benchLabel(model(item('c1', 'cad', 1)), views)).toBe(TWIN_COPY.metaUnknown)
  })

  it('a cad item is kept on the board: it reaches no part and is never missing', () => {
    const { parts, missing } = benchParts(model(item('c1', 'cad', 1)), views, [])
    expect([parts, missing]).toEqual([[], []])
  })
})

describe('itemStatus', () => {
  const six = [
    ...['a', 'b', 'c', 'd', 'e'].map((id) => view(id)),
    view('f', { status: { kind: 'not_connected', at: null, session_id: null } })
  ]

  it('five connected parts and one not connected is 5 of 6 with the worst part kind', () => {
    const { parts } = benchParts(model(item(ROVER, 'robot', 1)), six, [])
    expect(itemStatus(item(ROVER, 'robot', 1), parts)).toEqual({
      status: { kind: 'not_connected' },
      connected: 5,
      total: 6
    })
  })

  it('a single state when all agree', () => {
    const { parts } = benchParts(model(item(ROVER, 'robot', 1)), six.slice(0, 5), [])
    expect(itemStatus(item(ROVER, 'robot', 1), parts)).toEqual({
      status: { kind: 'connected' },
      connected: 5,
      total: 5
    })
  })

  it('ranks last seen worse than identifying, and keeps its time', () => {
    const mixed = [
      view('a', { status: { kind: 'identifying', at: null, session_id: null } }),
      view('b', { status: { kind: 'last_seen', at: '2026-11-16T10:00:00Z', session_id: null } }),
      view('c', { status: { kind: 'streaming', at: null, session_id: 's1' } })
    ]
    const { parts } = benchParts(model(item(ROVER, 'robot', 1)), mixed, [])
    expect(itemStatus(item(ROVER, 'robot', 1), parts)).toEqual({
      status: { kind: 'last_seen', at: '2026-11-16T10:00:00Z' },
      connected: 1,
      total: 3
    })
  })

  it('a last seen with no time reads not connected; an item with no part has none', () => {
    const bare = [lone('p', { status: { kind: 'last_seen', at: null, session_id: null } })]
    const { parts } = benchParts(model(item('p', 'part', 1)), bare, [])
    expect(itemStatus(item('p', 'part', 1), parts).status).toEqual({ kind: 'not_connected' })
    expect(itemStatus(item('x', 'part', 1), parts)).toEqual({
      status: { kind: 'not_connected' },
      connected: 0,
      total: 0
    })
  })

  it('counts the parts the item reaches, also a part listed under an older item', () => {
    const items = model(item('a', 'part', 1), item(ROVER, 'robot', 2, ['a', 'b']))
    const { parts } = benchParts(items, [view('a'), view('b')], [])
    expect(itemStatus(items.items[1], parts).total).toBe(2)
  })
})
