// SOLUSDEV-330 P2-16: the add menu's rows (live-bench.md §7). Pure: part views, the bench model,
// recent runs and a clock in; groups of rows out.
import { describe, expect, it } from 'vitest'
import type { BenchItem, PartView, PartViewStatus } from '../benchScreen.types'
import type { RunSummary } from '../runs/runsApi'
import type { CadNodeRow } from '../twin/twin.types'
import {
  buildAddMenu,
  type AddMenuGroup,
  type AddMenuHardwareRow,
  type AddMenuInput,
  type AddMenuRow
} from './benchAddMenuModel'

const NOW = Date.parse('2026-11-18T12:00:00Z')
const DAY = 86_400_000

const on: PartViewStatus = { kind: 'connected', at: null, session_id: 's1' }
const off: PartViewStatus = { kind: 'not_connected', at: null, session_id: null }
const seen = (ms: number): PartViewStatus => ({
  kind: 'last_seen',
  at: new Date(NOW - ms).toISOString(),
  session_id: null
})

const view = (id: string, extra: Partial<PartView> = {}): PartView => ({
  entity_id: id,
  name: id,
  model: null,
  root_id: 'rover',
  robot_id: 'rover',
  robot_name: 'Rover',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: off,
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})

const lone = (id: string, extra: Partial<PartView> = {}): PartView =>
  view(id, { root_id: id, robot_id: null, robot_name: null, robot_in_graph: null, ...extra })

const plain = (id: string, extra: Partial<PartView> = {}): PartView =>
  lone(id, { plain: true, ...extra })

const item = (id: string, kind: BenchItem['kind'], partIds?: string[]): BenchItem =>
  partIds
    ? { id, kind, part_ids: partIds, via: 'menu', added_at: 1 }
    : { id, kind, via: 'menu', added_at: 1 }

const run = (id: string, extra: Partial<RunSummary> = {}): RunSummary => ({
  id,
  robot_id: null,
  session_id: null,
  name: id,
  origin: 'live',
  status: 'completed',
  started_at: new Date(NOW - 3_600_000).toISOString(),
  ended_at: new Date(NOW - 3_000_000).toISOString(),
  packet_count: 1,
  drop_count: 0,
  artifact_id: null,
  ...extra
})

const menu = (extra: Partial<AddMenuInput> = {}): AddMenuGroup[] =>
  buildAddMenu({ views: [], items: [], runs: [], now: NOW, ...extra }).groups

const group = (groups: AddMenuGroup[], key: AddMenuGroup['key']): AddMenuGroup | undefined =>
  groups.find((g) => g.key === key)

const hardware = (g: AddMenuGroup | undefined): AddMenuHardwareRow[] =>
  (g?.rows ?? []).filter((r): r is AddMenuHardwareRow => r.type === 'hardware')

const names = (g: AddMenuGroup | undefined): string[] => hardware(g).map((r) => r.name)

describe('buildAddMenu', () => {
  it('builds rows from part views only, one row per robot', () => {
    const groups = menu({ views: [view('elbow'), view('wrist')] })
    const rows = hardware(group(groups, 'inGraph'))
    expect(rows).toHaveLength(1)
    expect(rows[0].name).toBe('Rover')
    expect(rows[0].parts.map((p) => p.name)).toEqual(['elbow', 'wrist'])
  })

  it('puts robots in the graph (and lone parts in the graph) first, the others second', () => {
    const groups = menu({
      views: [
        view('elbow'),
        view('arm2', { root_id: 'r2', robot_id: 'r2', robot_name: 'Kit', robot_in_graph: false }),
        lone('imu', { in_graph: true }),
        lone('load cell', { in_graph: false })
      ]
    })
    expect(names(group(groups, 'inGraph'))).toEqual(['Rover', 'imu'])
    expect(names(group(groups, 'notInGraph'))).toEqual(['Kit', 'load cell'])
  })

  it('lists connected rows first in each group', () => {
    const groups = menu({ views: [lone('a'), lone('b', { status: on }), lone('c')] })
    expect(names(group(groups, 'inGraph'))).toEqual(['b', 'a', 'c'])
  })

  it('reads a robot as connected when any of its parts is', () => {
    const groups = menu({ views: [view('elbow'), view('wrist', { status: on })] })
    const [rover] = hardware(group(groups, 'inGraph'))
    expect(rover.connected).toBe(true)
    expect(rover.status).toBe('connected')
    expect(rover.add).toEqual({ id: 'rover', kind: 'robot' })
  })

  it('makes a plain connection one row that adds a robot item and reads unknown, streaming', () => {
    const live = plain('usb', { status: { kind: 'streaming', at: null, session_id: 's' } })
    const [row] = hardware(group(menu({ views: [live] }), 'inGraph'))
    expect(row.add).toEqual({ id: 'usb', kind: 'robot' })
    expect(row.status).toBe('unknown, streaming')
    expect(row.parts).toEqual([])
    expect(row.partsLine).toBeNull()
  })

  it('words a robot sub-line with three names and the rest counted', () => {
    const parts = ['elbow', 'wrist_cam', 'lidar', 'p4', 'p5', 'p6', 'p7'].map((id) => view(id))
    const [rover] = hardware(group(menu({ views: parts }), 'inGraph'))
    // The names in natural order (entry 237), not the order the server sent.
    expect(rover.partsLine).toBe('Pick single parts: elbow, lidar, p4 and 4 more')
    expect(rover.parts).toHaveLength(7)
    const short = hardware(group(menu({ views: parts.slice(0, 2) }), 'inGraph'))[0]
    expect(short.partsLine).toBe('Pick single parts: elbow and wrist_cam')
  })

  it('lists a robot’s parts by name in natural order, ties by id, in the rows and the sub-line', () => {
    const parts = [
      view('s10', { name: 'servo 10' }),
      view('s2', { name: 'servo 2' }),
      view('s1b', { name: 'servo 1' }),
      view('s1a', { name: 'servo 1' })
    ]
    const [rover] = hardware(group(menu({ views: parts }), 'inGraph'))
    expect(rover.parts.map((p) => p.key)).toEqual(['s1a', 's1b', 's2', 's10'])
    expect(rover.partsLine).toBe('Pick single parts: servo 1, servo 1, servo 2 and 1 more')
    expect(rover.name).toBe('Rover')
  })

  it('adds a robot item with that part picked from a part row', () => {
    const [rover] = hardware(group(menu({ views: [view('elbow', { status: on })] }), 'inGraph'))
    expect(rover.parts[0].add).toEqual({ id: 'rover', kind: 'robot', part_ids: ['elbow'] })
  })

  it('adds a lone part as a part item', () => {
    const [imu] = hardware(group(menu({ views: [lone('imu', { status: on })] }), 'inGraph'))
    expect(imu.add).toEqual({ id: 'imu', kind: 'part' })
    expect(imu.partsLine).toBeNull()
  })
})

describe('buildAddMenu: the bench, the words and the search', () => {
  it('marks what is on the bench and offers no button for it', () => {
    const views = [view('elbow', { status: on }), view('wrist', { status: on })]
    const whole = hardware(group(menu({ views, items: [item('rover', 'robot')] }), 'inGraph'))[0]
    expect(whole.onBench).toBe(true)
    expect(whole.add).toBeNull()
    expect(whole.parts.every((p) => p.onBench && p.add === null)).toBe(true)
    const picked = hardware(
      group(menu({ views, items: [item('rover', 'robot', ['elbow'])] }), 'inGraph')
    )[0]
    expect(picked.onBench).toBe(false)
    expect(picked.add).toEqual({ id: 'rover', kind: 'robot' })
    expect(picked.parts.map((p) => p.onBench)).toEqual([true, false])
    const lonePart = hardware(
      group(menu({ views: [lone('imu', { status: on })], items: [item('imu', 'part')] }), 'inGraph')
    )[0]
    expect(lonePart.onBench).toBe(true)
  })

  it('words not-connected status in lower case with no button', () => {
    const groups = menu({
      views: [lone('motor_driver board'), lone('load cell', { status: seen(2 * DAY) })]
    })
    const rows = hardware(group(groups, 'inGraph'))
    expect(rows.map((r) => r.status)).toEqual(['not connected', 'last seen 2 days ago'])
    expect(rows.every((r) => r.add === null && !r.connected)).toBe(true)
  })

  it('searches by name and model, case-insensitive', () => {
    const views = [
      lone('imu', { model: 'IMU-9', status: on }),
      lone('load cell'),
      view('elbow', { model: 'Servo A' })
    ]
    expect(names(group(menu({ views, query: 'servo' }), 'inGraph'))).toEqual(['Rover'])
    expect(names(group(menu({ views, query: 'imu-9' }), 'inGraph'))).toEqual(['imu'])
    expect(names(group(menu({ views, query: 'LOAD' }), 'inGraph'))).toEqual(['load cell'])
    expect(names(group(menu({ views, query: 'rover' }), 'inGraph'))).toEqual(['Rover'])
  })

  it('leaves out a group with no rows', () => {
    const groups = menu({ views: [lone('imu')] })
    expect(group(groups, 'notInGraph')).toBeUndefined()
    expect(groups.map((g) => g.key)).toEqual(['inGraph', 'workspace', 'recordings'])
    const searched = menu({ views: [lone('imu')], query: 'zzz-nothing' })
    expect(searched).toEqual([])
  })

  it('never mentions a part that is not in the part views', () => {
    // The server cut the hidden part `secret` out of the read: only `elbow` came back. The stored
    // bench still names it (an item put there before it was hidden): its one way into the menu.
    const items = [item('secret', 'part'), item('rover', 'robot', ['elbow', 'secret'])]
    const views = [view('elbow')]
    const all = menu({ views, items })
    const rows = hardware(group(all, 'inGraph'))
    expect(rows.map((row) => row.key)).toEqual(['rover'])
    expect(rows[0].parts.map((part) => part.key)).toEqual(['elbow'])
    expect(rows[0].partsLine).toBe('Pick single parts: elbow')
    expect(JSON.stringify(all)).not.toContain('secret')
    expect(menu({ views, items, query: 'secret' })).toEqual([])
  })
})

describe('buildAddMenu: the workspace and recordings rows', () => {
  it('lists the workspace rows of the table: the Simulation row alone with no CAD rows', () => {
    const rows = group(menu(), 'workspace')?.rows ?? []
    expect(rows.map((r) => r.type)).toEqual(['sim'])
    // P9-17: an action row with its own `[Open]`, no longer a note; it lists no scene and no test.
    expect(rows[0]).toEqual({
      type: 'sim',
      key: 'sim',
      title: 'Simulation scenes and tests',
      sub: 'They are added from the Simulation node.',
      open: 'Open'
    })
  })

  it('matches the Simulation row by its title, like the other rows', () => {
    const rows = (query: string): AddMenuRow[] => group(menu({ query }), 'workspace')?.rows ?? []
    expect(rows('simulation').map((r) => r.key)).toEqual(['sim'])
    expect(rows('  SCENES AND tests ').map((r) => r.key)).toEqual(['sim'])
    expect(rows('Simulation node')).toEqual([])
  })
})

// SOLUSDEV-330 P8-16 (live-bench.md §7): the CAD rows come from `GET /bench/cad-nodes`; the
// scene row and the CAD note row are gone.
describe('buildAddMenu: the CAD rows', () => {
  const arm: CadNodeRow = { id: 'cad-arm', name: 'Arm assembly', kind: 'assembly', sourceName: 'w' }
  const gripper: CadNodeRow = { id: 'cad-grip', name: 'gripper', kind: 'part', sourceName: 'w' }
  const workspace = (extra: Partial<AddMenuInput> = {}): AddMenuRow[] =>
    group(menu({ cadNodes: [arm, gripper], ...extra }), 'workspace')?.rows ?? []

  it('lists the read rows first in From the workspace, each `assembly` or `part`, with Add', () => {
    const rows = workspace()
    expect(group(menu({ cadNodes: [arm] }), 'workspace')?.title).toBe('From the workspace')
    expect(rows.map((r) => r.key)).toEqual(['cad-arm', 'cad-grip', 'sim'])
    expect(rows[0]).toEqual({
      type: 'cad',
      key: 'cad-arm',
      title: 'Arm assembly',
      sub: 'assembly',
      onBench: false,
      add: { id: 'cad-arm', kind: 'cad' }
    })
    expect(rows[1]).toMatchObject({ title: 'gripper', sub: 'part', add: { kind: 'cad' } })
  })

  // P11-A item 7: rows of one name are told apart by their source when it differs, else by their
  // place among the rows of that name, in the read's (stable) order.
  it('tells rows of one name apart by their source, or by their place among them', () => {
    const body = (id: string, sourceName: string): CadNodeRow => ({
      id,
      name: 'Base:1__Body1',
      kind: 'part',
      sourceName
    })
    const subs = (nodes: CadNodeRow[]): string[] =>
      (group(menu({ cadNodes: nodes }), 'workspace')?.rows ?? []).flatMap((r) =>
        r.type === 'cad' ? [r.sub] : []
      )
    expect(subs([body('a', 'Rover'), body('b', 'Arm'), gripper])).toEqual([
      'part · Rover',
      'part · Arm',
      'part'
    ])
    expect(subs([body('a', 'Rover'), body('b', 'Rover'), body('c', 'Rover')])).toEqual([
      'part · 1 of 3',
      'part · 2 of 3',
      'part · 3 of 3'
    ])
  })

  it('reads On the bench with no button for a node already on the bench', () => {
    const rows = workspace({ items: [item('cad-arm', 'cad'), item('cad-grip', 'part')] })
    expect(rows[0]).toMatchObject({ key: 'cad-arm', onBench: true, add: null })
    // Only a `cad` item puts a CAD node on the bench: a part with the same id does not.
    expect(rows[1]).toMatchObject({ key: 'cad-grip', onBench: false })
  })

  it('draws no CAD row and, with nothing else, no group when the read has none', () => {
    expect(group(menu({ cadNodes: [] }), 'workspace')?.rows.map((r) => r.key)).toEqual(['sim'])
    expect(group(menu({ cadNodes: [], query: 'zzz-nothing' }), 'workspace')).toBeUndefined()
  })

  it('leaves the search to the read: the rows it answered for the query all stand', () => {
    const rows = workspace({ query: 'grip' })
    expect(rows.map((r) => r.key)).toEqual(['cad-arm', 'cad-grip'])
  })

  it('has no scene row and no CAD note row any more', () => {
    const all = JSON.stringify(menu({ items: [item('scene', 'scene')] }))
    expect(all).not.toContain('Scene model (URDF or MJCF)')
    expect(all).not.toContain('coming in a later update')
    expect(group(menu({ query: 'urdf' }), 'workspace')).toBeUndefined()
  })
})

describe('buildAddMenu: the recordings rows', () => {
  it('lists past sessions newest first with Open, then the file row', () => {
    const older = run('older', {
      started_at: new Date(NOW - 7_200_000).toISOString(),
      ended_at: new Date(NOW - 7_000_000).toISOString()
    })
    const running = run('live', { status: 'running', ended_at: null })
    const rows = group(menu({ runs: [older, run('newer'), running] }), 'recordings')?.rows ?? []
    expect(rows.map((r) => r.type)).toEqual(['run', 'run', 'file'])
    expect(rows.map((r) => (r.type === 'run' ? r.run.id : r.key))).toEqual([
      'newer',
      'older',
      'file'
    ])
    expect(rows[0]).toMatchObject({ label: 'newer · 10 min · today' })
    // P6 opens files: the row is an action row with `[Open]`, no longer a note.
    expect(rows[2]).toEqual({
      type: 'file',
      key: 'file',
      title: 'MCAP file or ROS bag',
      sub: 'Open a recording from a file. A recording never creates a part.',
      open: 'Open'
    })
  })

  it('matches the file row by its title, like the other rows', () => {
    const rows = (query: string): AddMenuRow[] => group(menu({ query }), 'recordings')?.rows ?? []
    expect(rows('ros bag').map((r) => r.key)).toEqual(['file'])
    expect(rows('MCAP').map((r) => r.key)).toEqual(['file'])
    expect(rows('never creates')).toEqual([])
    expect(group(menu({ query: 'zzz-nothing' }), 'recordings')).toBeUndefined()
  })

  it('ends with Onboard new hardware', () => {
    expect(buildAddMenu({ views: [], items: [], runs: [], now: NOW }).onboard).toBe(
      'Onboard new hardware'
    )
  })

  it('does not change its inputs', () => {
    const views = [lone('b'), lone('a', { status: on })]
    const frozen = JSON.stringify(views)
    menu({ views })
    expect(JSON.stringify(views)).toBe(frozen)
  })
})

// SOLUSDEV-330 P5-14 (live-bench.md §7): presence never sees a camera, so a camera part's row
// reads this computer's video inputs instead.
describe('buildAddMenu: a camera part', () => {
  const video = [
    {
      name: 'frame',
      unit: null,
      display: 'video',
      range: null,
      role: null,
      declared: true,
      live: true
    }
  ] as PartView['channels']
  const cam = lone('bench_cam', { channels: video, status: off })
  const wristCam = view('wrist_cam', { channels: video, status: on })

  it('reads cameraHere with Add when this computer lists a video input', () => {
    const [row] = hardware(group(menu({ views: [cam], cameraHere: true }), 'inGraph'))
    expect(row).toMatchObject({ status: 'a camera is on this computer', connected: true })
    expect(row.add).toEqual({ id: 'bench_cam', kind: 'part' })
  })

  it('reads noCameraHere with no button when none, whatever presence says', () => {
    const lonely = hardware(group(menu({ views: [cam], cameraHere: false }), 'inGraph'))[0]
    expect(lonely).toMatchObject({ status: 'no camera on this computer', connected: false })
    expect(lonely.add).toBeNull()
    const [robot] = hardware(group(menu({ views: [view('elbow'), wristCam] }), 'inGraph'))
    const camRow = robot.parts.find((p) => p.name === 'wrist_cam')
    expect(camRow).toMatchObject({ status: 'no camera on this computer', add: null })
  })

  it("a robot's camera part row adds the robot with the camera picked", () => {
    const [robot] = hardware(
      group(menu({ views: [view('elbow'), wristCam], cameraHere: true }), 'inGraph')
    )
    const camRow = robot.parts.find((p) => p.name === 'wrist_cam')
    expect(camRow).toMatchObject({ status: 'a camera is on this computer' })
    expect(camRow?.add).toEqual({ id: 'rover', kind: 'robot', part_ids: ['wrist_cam'] })
  })

  // P10 on-screen record, defect 1: a camera part the robot streams (named by a topic or another
  // key that is not this computer's `uvc:` binding) is the robot's camera: its words and Add are
  // its part view's status, as every robot part's, never this computer's video inputs.
  it("a robot computer's camera part reads its status, not this computer's cameras", () => {
    const topicCam = view('bag camera', {
      channels: video,
      status: on,
      device_keys: ['/camera/image_raw']
    })
    const [robot] = hardware(
      group(menu({ views: [view('arm', { status: on }), topicCam], cameraHere: false }), 'inGraph')
    )
    expect(robot).toMatchObject({ status: 'connected', connected: true })
    expect(robot.add).toEqual({ id: 'rover', kind: 'robot' })
    const camRow = robot.parts.find((p) => p.name === 'bag camera')
    expect(camRow).toMatchObject({ status: 'connected', connected: true })
    expect(camRow?.add).toEqual({ id: 'rover', kind: 'robot', part_ids: ['bag camera'] })
    const unplugged = { ...topicCam, status: off }
    const [quiet] = hardware(group(menu({ views: [unplugged], cameraHere: true }), 'inGraph'))
    expect(quiet.parts[0]).toMatchObject({ status: 'not connected', add: null })
  })

  it("a camera part bound to this computer's camera keeps this computer's words", () => {
    const own = view('wrist_cam', { channels: video, status: on, device_keys: ['uvc:SN-1'] })
    const [robot] = hardware(group(menu({ views: [own], cameraHere: false }), 'inGraph'))
    expect(robot.parts[0]).toMatchObject({ status: 'no camera on this computer', add: null })
  })

  it('a camera already on the bench reads its camera words with no button', () => {
    const items = [item('bench_cam', 'part')]
    const [row] = hardware(group(menu({ views: [cam], items, cameraHere: true }), 'inGraph'))
    expect(row).toMatchObject({ onBench: true, add: null })
  })
})
