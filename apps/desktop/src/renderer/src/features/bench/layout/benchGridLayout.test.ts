// SOLUSDEV-330 P2-09: the grid (live-bench.md §5 and Appendix B, spec 1.11).
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type {
  BenchItem,
  BenchPart,
  BenchWindowSpec,
  DerivedWindow,
  PartView,
  PartViewChannel,
  PartViewGroup,
  WindowKind
} from '../benchScreen.types'
import { benchParts } from './benchBoardModel'
import { layoutBenchWindows } from './benchGridLayout'

const view = (id: string, extra: Partial<PartView> = {}): PartView => ({
  entity_id: id,
  name: id,
  model: null,
  root_id: 'robot',
  robot_id: 'robot',
  robot_name: 'Rover',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: 'session-real' },
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})

const part = (
  id: string,
  kind: WindowKind,
  addedAt: number,
  subassembly: PartViewGroup | null = null
): BenchPart => ({ partId: id, itemId: id, addedAt, kind, view: view(id, { subassembly }) })

interface Bench {
  /** The bench holds no item at all (the default here: a bench with something on it). */
  empty?: boolean
  parts?: BenchPart[]
  twinAt?: number | null
  derivedAt?: Partial<Record<DerivedWindow, number>>
  liveLinks?: number
  liveSessions?: number
  rawChannels?: number
}

const layout = (bench: Bench): BenchWindowSpec[] =>
  layoutBenchWindows({
    empty: bench.empty ?? false,
    parts: bench.parts ?? [],
    twinAt: bench.twinAt ?? null,
    derivedAt: bench.derivedAt ?? {},
    liveLinks: bench.liveLinks ?? 0,
    liveSessions: bench.liveSessions ?? 0,
    rawChannels: bench.rawChannels ?? 0,
    view: { kind: 'live' }
  })

const shape = (specs: BenchWindowSpec[]): [string, string, number][] =>
  specs.map((s) => [s.key, s.kind, s.span])

const imuBench: Bench = {
  parts: [part('imu', 'imu', 100)],
  liveSessions: 1,
  derivedAt: { datacheck: 150 }
}

describe('layoutBenchWindows', () => {
  it('one add button when empty: the whole grid is one add window of span 6', () => {
    const specs = layout({ empty: true })
    expect(specs).toHaveLength(1)
    expect(specs[0]).toMatchObject({ kind: 'add', base: 6, span: 6, empty: true, partIds: [] })
  })

  it('a bench whose items reach no visible part keeps the small add tile', () => {
    // Something is on the bench (a part the person can no longer see): the bench is not empty,
    // so the grid is the add tile of base 2 and never the whole-bench button.
    const specs = layout({ empty: false })
    expect(specs).toHaveLength(1)
    expect(specs[0]).toMatchObject({ key: 'add', kind: 'add', base: 2, partIds: [] })
    expect(specs[0].empty).toBeUndefined()
  })

  it('one IMU with a live session and no live link: IMU 3, Data check 3, add 2', () => {
    expect(shape(layout(imuBench))).toEqual([
      ['part:imu', 'imu', 3],
      ['datacheck', 'datacheck', 3],
      ['add', 'add', 2]
    ])
    expect(layout(imuBench).at(-1)?.empty).toBeUndefined()
  })

  it('with its link live the Topology window is on the second row beside the add tile', () => {
    expect(shape(layout({ ...imuBench, liveLinks: 1 }))).toEqual([
      ['part:imu', 'imu', 3],
      ['datacheck', 'datacheck', 3],
      ['topology', 'topology', 2],
      ['add', 'add', 2]
    ])
  })

  it('adding a part does not rearrange: the actuator goes after the IMU and Data check', () => {
    const before = shape(layout(imuBench))
    const after = shape(
      layout({ ...imuBench, parts: [...(imuBench.parts ?? []), part('elbow', 'actuator', 200)] })
    )
    expect(after.slice(0, 2)).toEqual(before.slice(0, 2))
    expect(after.slice(2)).toEqual([
      ['part:elbow', 'actuator', 3],
      ['add', 'add', 2]
    ])
  })

  it('a second actuator turns the first one into the actuators window in the same slot', () => {
    const one = layout({ parts: [part('imu', 'imu', 100), part('elbow', 'actuator', 200)] })
    const two = layout({
      parts: [
        part('imu', 'imu', 100),
        part('elbow', 'actuator', 200),
        part('wrist', 'actuator', 50)
      ]
    })
    expect(one.find((s) => s.key === 'part:elbow')?.slotAt).toBe(200)
    const group = two.find((s) => s.kind === 'actuators')
    expect(group).toMatchObject({ key: 'actuators', slotAt: 50, base: 3 })
    expect(group?.partIds).toEqual(['wrist', 'elbow'])
    expect(two.map((s) => s.key)).toEqual(['actuators', 'part:imu', 'add'])
  })
})

describe('layoutBenchWindows: slots', () => {
  it('the actuators window keeps the slot of its first actuator', () => {
    const specs = layout({
      parts: [part('elbow', 'actuator', 10), part('imu', 'imu', 20), part('wrist', 'actuator', 30)]
    })
    expect(specs.map((s) => s.key)).toEqual(['actuators', 'part:imu', 'add'])
  })

  it('a derived window with no derivedAt sorts after the part windows, topology, datacheck, raw', () => {
    const specs = layout({
      parts: [part('imu', 'imu', 100)],
      liveLinks: 1,
      liveSessions: 1,
      rawChannels: 2
    })
    expect(specs.map((s) => s.key)).toEqual(['part:imu', 'topology', 'datacheck', 'raw', 'add'])
    expect(Number.isFinite(specs[1].slotAt)).toBe(false)
  })

  it('a derived window with a derivedAt keeps its slot when a part is added later', () => {
    const specs = layout({
      parts: [part('imu', 'imu', 100), part('late', 'scalar', 300)],
      liveSessions: 1,
      derivedAt: { datacheck: 150 }
    })
    expect(specs.map((s) => s.key)).toEqual(['part:imu', 'datacheck', 'part:late', 'add'])
  })

  it('windows of the same slot are ordered by key', () => {
    const specs = layout({ parts: [part('b', 'scalar', 5), part('a', 'scalar', 5)] })
    expect(specs.map((s) => s.key)).toEqual(['part:a', 'part:b', 'add'])
  })
})

describe('layoutBenchWindows: the twin (SOLUSDEV-330 P8-13)', () => {
  it('a twin gets span 3 at its twin_at slot', () => {
    const specs = layout({ twinAt: 7 })
    expect(specs[0]).toMatchObject({ key: 'twin', kind: 'twin', base: 3, slotAt: 7, partIds: [] })
  })

  it('sorts before part windows at equal slot time, and after an earlier part', () => {
    const same = layout({
      parts: [part('a', 'scalar', 5), part('elbow', 'actuator', 5)],
      twinAt: 5
    })
    expect(same.map((s) => s.key)).toEqual(['twin', 'part:a', 'part:elbow', 'add'])
    const earlier = layout({ parts: [part('a', 'scalar', 4)], twinAt: 5 })
    expect(earlier.map((s) => s.key)).toEqual(['part:a', 'twin', 'add'])
  })

  it('keeps its slot when a part joins: no existing window moves', () => {
    const before = layout({ parts: [part('imu', 'imu', 1)], twinAt: 2 })
    const after = layout({ parts: [part('imu', 'imu', 1), part('late', 'scalar', 9)], twinAt: 2 })
    expect(shape(after).slice(0, 2)).toEqual(shape(before).slice(0, 2))
    expect(after.map((s) => s.key)).toEqual(['part:imu', 'twin', 'part:late', 'add'])
  })

  it('no twin window without a twin_at', () => {
    expect(layout({ parts: [part('a', 'scalar', 1)] }).some((s) => s.kind === 'twin')).toBe(false)
    expect(layout({ parts: [part('a', 'scalar', 1)], twinAt: null }).map((s) => s.key)).toEqual([
      'part:a',
      'add'
    ])
  })

  it('draws no scene window (the Scene window is retired; the twin draws a scene model)', () => {
    const specs = layout({ parts: [part('a', 'actuator', 1)], twinAt: 2 })
    expect(specs.some((s) => s.kind === 'scene')).toBe(false)
    expect(shape(specs)).toEqual([
      ['part:a', 'actuator', 3],
      ['twin', 'twin', 3],
      ['add', 'add', 2]
    ])
    expect(shape(layout({ empty: false }))).toEqual([['add', 'add', 2]])
  })
})

describe('layoutBenchWindows: groups and kinds', () => {
  it('groups follow subassembly, with Other last', () => {
    const arm = { id: 'g-arm', name: 'Arm' }
    const base = { id: 'g-base', name: 'Base' }
    const specs = layout({
      parts: [
        part('loose', 'actuator', 1),
        part('elbow', 'actuator', 2, arm),
        part('wheel', 'actuator', 3, base),
        part('wrist', 'actuator', 4, arm)
      ]
    })
    expect(specs[0].groups).toEqual([
      { id: 'g-arm', name: 'Arm', partIds: ['elbow', 'wrist'] },
      { id: 'g-base', name: 'Base', partIds: ['wheel'] },
      { id: null, name: 'Other', partIds: ['loose'] }
    ])
  })

  it('one group and no tabs when no part has a sub-assembly, or all share one', () => {
    const none = layout({ parts: [part('a', 'actuator', 1), part('b', 'actuator', 2)] })
    expect(none[0].groups).toEqual([{ id: null, name: 'Other', partIds: ['a', 'b'] }])
    const arm = { id: 'g-arm', name: 'Arm' }
    const shared = layout({ parts: [part('a', 'actuator', 1, arm), part('b', 'actuator', 2, arm)] })
    expect(shared[0].groups).toEqual([{ id: 'g-arm', name: 'Arm', partIds: ['a', 'b'] }])
  })

  it('a camera part and a lidar part each get a span-2 window', () => {
    const specs = layout({ parts: [part('cam', 'camera', 1), part('lid', 'lidar', 2)] })
    expect(shape(specs)).toEqual([
      ['part:cam', 'camera', 2],
      ['part:lid', 'lidar', 2],
      ['add', 'add', 2]
    ])
    expect(specs[0].partIds).toEqual(['cam'])
    expect(specs[1].partIds).toEqual(['lid'])
  })

  it('two camera parts give one cameras spec of span 4, in the slot of the first', () => {
    const specs = layout({
      parts: [part('cam-b', 'camera', 5), part('cam-a', 'camera', 3), part('lid', 'lidar', 4)]
    })
    expect(shape(specs)).toEqual([
      ['cameras', 'cameras', 4],
      ['part:lid', 'lidar', 2],
      ['add', 'add', 2]
    ])
    expect(specs[0].partIds).toEqual(['cam-a', 'cam-b'])
    expect(specs[0].slotAt).toBe(3)
    expect(specs[0].groups).toBeUndefined()
  })
})

describe('layoutBenchWindows: packing', () => {
  it('raw appears only with raw channels', () => {
    expect(layout({ parts: [part('a', 'scalar', 1)] }).some((s) => s.kind === 'raw')).toBe(false)
    const specs = layout({ parts: [part('a', 'scalar', 1)], rawChannels: 3 })
    expect(specs.find((s) => s.kind === 'raw')).toMatchObject({ base: 4 })
  })

  it('the add tile row is never widened', () => {
    expect(shape(layout({ parts: [part('a', 'scalar', 1)] }))).toEqual([
      ['part:a', 'scalar', 2],
      ['add', 'add', 2]
    ])
    expect(shape(layout({ parts: [part('a', 'actuator', 1)], twinAt: 2 }))).toEqual([
      ['part:a', 'actuator', 3],
      ['twin', 'twin', 3],
      ['add', 'add', 2]
    ])
  })

  it('a closed row gives a track to each base-2 window, then the rest to its last window', () => {
    const specs = layout({
      parts: [part('a', 'scalar', 1), part('b', 'scalar', 2), part('c', 'actuator', 3)],
      rawChannels: 1,
      derivedAt: { raw: 4 }
    })
    expect(shape(specs)).toEqual([
      ['part:a', 'scalar', 3],
      ['part:b', 'scalar', 3],
      ['part:c', 'actuator', 6],
      ['raw', 'raw', 4],
      ['add', 'add', 2]
    ])
  })
})

describe('layoutBenchWindows: sim and real sessions', () => {
  it("a sim session's parts give the same specs as the same parts on a real session", () => {
    // Both sides come through the real path (the item, the part views, the session): nothing here
    // is handed its window kind, and the sim side reaches its parts through a `session` item.
    const channel = (name: string, display: PartViewChannel['display']): PartViewChannel => ({
      name,
      unit: null,
      display,
      range: null,
      role: null,
      declared: true,
      live: true
    })
    const viewsOn = (sessionId: string): PartView[] =>
      [
        view('elbow', { channels: [channel('position', 'angle')] }),
        view('imu', { channels: [channel('yaw', 'plot')] })
      ].map((v) => ({ ...v, status: { kind: 'connected', at: null, session_id: sessionId } }))
    const sessionOf = (id: string, extra: Partial<BenchSession>): BenchSession => ({
      id,
      mode: 'real',
      provider: 'parts',
      status: 'active',
      link: 'streaming',
      label: id,
      created_at: '2026-11-18T10:00:00Z',
      ended_at: null,
      device: null,
      device_ids: [],
      counts: { ingested: 0, unresolved: 0 },
      last_summary: null,
      part_ids: ['elbow', 'imu'],
      ...extra
    })
    const sim = sessionOf('s-sim', {
      mode: 'sim',
      provider: 'mujoco',
      device_ids: ['j3'],
      subject: { kind: 'scene', root_id: null, name: 'Arm scene', part_ids: [] }
    })
    const onBench = (id: string, kind: BenchItem['kind']): BenchItem => ({
      id,
      kind,
      via: 'menu',
      added_at: 100
    })
    const simParts = benchParts({ items: [onBench('s-sim', 'session')] }, viewsOn('s-sim'), [
      sim
    ]).parts
    const realParts = benchParts(
      { items: [onBench('elbow', 'part'), onBench('imu', 'part')] },
      viewsOn('s-real'),
      [sessionOf('s-real', {})]
    ).parts
    const kinds = (parts: BenchPart[]): [string, string][] => parts.map((p) => [p.partId, p.kind])
    expect(kinds(simParts)).toEqual([
      ['elbow', 'actuator'],
      ['imu', 'imu']
    ])
    expect(kinds(realParts)).toEqual(kinds(simParts))

    const counts: Bench = { liveSessions: 1, liveLinks: 1, derivedAt: { datacheck: 150 } }
    const simSpecs = layout({ ...counts, parts: simParts })
    expect(simSpecs).toEqual(layout({ ...counts, parts: realParts }))
    expect(simSpecs.map((s) => s.key)).toEqual([
      'part:elbow',
      'part:imu',
      'datacheck',
      'topology',
      'add'
    ])
  })
})
