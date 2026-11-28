// SOLUSDEV-330 P2-20: the bench grid (live-bench.md §5 and §6): it maps each window spec to its
// window, in order, with its span; the add tile is last; the no-twin line spans the grid; a kind it
// does not know draws nothing; a derived window with no slot yet is reported once.
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DetectedDeviceOut } from '../../../lib/api/hardware'
import type { Finding } from '../../../lib/api/findings'
import type { BenchDeviceRecent, BenchSession } from '../../../lib/api/resources'
import { useDeviceStore } from '../../hardware/deviceStore'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type {
  BenchPart,
  BenchWindowKind,
  BenchWindowSpec,
  PartView,
  PartViewChannel,
  SessionLink,
  WindowKind
} from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { benchSampleRing } from '../data/benchSampleRing'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { BenchChecks } from '../data/useBenchChecks'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import type { Twin } from '../twin/twin.types'
import { BenchWindowGrid, type BenchWindowGridProps } from './BenchWindowGrid'

vi.mock('../scene/ScenePanel', () => ({
  ScenePanel: () => <p>scene panel</p>
}))
// The twin window is P8-15's own (twin/TwinWindow.test.tsx): the grid hands it the twin read.
const twinCalls = vi.hoisted(() => [] as Record<string, unknown>[])
vi.mock('../twin/TwinWindow', () => ({
  TwinWindow: (props: Record<string, unknown> & { twin: Twin }) => {
    twinCalls.push(props)
    return <p>twin window of {props.twin.roots[0]?.name}</p>
  }
}))

// The camera windows open this computer's camera: the grid's part is what props it hands them.
const cameraCalls = vi.hoisted(() => ({ lone: [] as unknown[], group: [] as unknown[] }))
vi.mock('../windows/CameraWindow', () => ({
  CameraWindow: (props: unknown) => {
    cameraCalls.lone.push(props)
    return <p>camera window</p>
  }
}))
vi.mock('../windows/CamerasGroupWindow', () => ({
  CamerasGroupWindow: (props: unknown) => {
    cameraCalls.group.push(props)
    return <p>cameras window</p>
  }
}))

const ELBOW = '00000000-0000-4000-8000-000000000012'
const WRIST = '00000000-0000-4000-8000-000000000013'
const IMU = '00000000-0000-4000-8000-000000000014'
const CELL = '00000000-0000-4000-8000-000000000015'
const ROOT = '00000000-0000-4000-8000-000000000010'
const USB = 'serial:ttyUSB0'

const channel = (name: string, display: PartViewChannel['display'] = 'plot'): PartViewChannel => ({
  name,
  unit: null,
  display,
  range: null,
  role: null,
  declared: true,
  live: true
})
const view = (id: string, name: string, channels: PartViewChannel[], keys: string[]): PartView => ({
  entity_id: id,
  name,
  model: id === ELBOW ? 'servo A' : null,
  root_id: ROOT,
  robot_id: ROOT,
  robot_name: 'arm',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: keys,
  channels,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: 's1' },
  subassembly: null,
  cad_node_id: id === IMU ? 'cad-1' : null,
  truncated: false
})
const part = (kind: WindowKind, at: number, pv: PartView): BenchPart => ({
  partId: pv.entity_id,
  itemId: ROOT,
  addedAt: at,
  kind,
  view: pv
})
const PARTS: BenchPart[] = [
  part('actuator', 1, view(ELBOW, 'elbow', [channel('elbow.position', 'angle')], [`${USB}/elbow`])),
  part('actuator', 2, view(WRIST, 'wrist', [channel('wrist.position', 'angle')], [`${USB}/wrist`])),
  part(
    'imu',
    3,
    view(IMU, 'imu', [channel('imu.accel_x'), channel('imu.gyro_x')], ['serial:ttyACM0'])
  ),
  part('scalar', 4, view(CELL, 'load cell', [channel('cell.load')], ['udp:cell']))
]

const LINK: SessionLink = {
  source: 'serial:ttyUSB0',
  device_ref: 'serial:ttyUSB0',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 50,
  packets: 500,
  dropped: 0,
  lost_pct: 0,
  last_at: '2026-11-18T10:00:02Z',
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null
}
const LINKS: BenchLinkRow[] = [{ sessionId: 's1', mine: true, link: LINK }]
const CHECK: PartCheck = {
  part_id: ELBOW,
  root_id: ROOT,
  channels: [{ name: 'elbow.position', unit: 'deg' }],
  references: [],
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
}
const CHECKS: BenchChecks = {
  bySession: new Map(),
  byPart: new Map([[ELBOW, CHECK]]),
  assessed: true,
  failed: false
}
const FINDING: Finding = {
  id: 'fa',
  rule_id: 'stream_gap',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'elbow went silent',
  explanation: '',
  detail: null,
  subjects: [ELBOW],
  evidence: {},
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z'
}

const now = Date.now()
const DEVICES: BenchDeviceRecent[] = [
  {
    device_id: 'serial:ttyUSB0/elbow',
    resolved_entity_id: ELBOW,
    signals: [
      {
        signal: 'elbow.position',
        points: [
          { timestamp: new Date(now - 40).toISOString(), value: 1 },
          { timestamp: new Date(now - 20).toISOString(), value: 2 }
        ]
      }
    ]
  },
  {
    device_id: 'serial:ttyACM9',
    resolved_entity_id: null,
    signals: [{ signal: 'a0', points: [] }]
  }
]

const spec = (
  key: string,
  kind: BenchWindowKind,
  span: BenchWindowSpec['span'],
  partIds: string[] = [],
  slotAt = 1
): BenchWindowSpec => ({ key, kind, base: span, span, partIds, slotAt })

const SPECS: BenchWindowSpec[] = [
  { ...spec('actuators', 'actuators', 3, [ELBOW, WRIST]), groups: [] },
  spec(`part:${IMU}`, 'imu', 3, [IMU], 3),
  spec(`part:${CELL}`, 'scalar', 2, [CELL], 4),
  spec('scene', 'scene', 3, [], 5),
  spec('topology', 'topology', 2, [], 6),
  spec('datacheck', 'datacheck', 3, [], 7),
  spec('raw', 'raw', 4, [], 8),
  spec('add', 'add', 2, [], Number.POSITIVE_INFINITY)
]

const realtime: BenchRealtimeData = {
  project: 'p1',
  ready: true,
  blocked: false,
  clock: 0,
  devices: DEVICES,
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
}

function props(extra: Partial<BenchWindowGridProps> = {}): BenchWindowGridProps {
  return {
    projectId: 'p1',
    specs: SPECS,
    parts: PARTS,
    links: LINKS,
    checks: CHECKS,
    findingsByPart: new Map([[ELBOW, [FINDING]]]),
    picks: {},
    handlers: { onAdd: vi.fn(), onPick: vi.fn(), onDerivedSeen: vi.fn() },
    ...extra
  }
}
const withRealtime = (node: ReactNode): ReactNode => (
  <BenchRealtimeContext.Provider value={realtime}>{node}</BenchRealtimeContext.Provider>
)
const grid = (): HTMLElement => document.querySelector('.bench-grid') as HTMLElement
const spans = (): (string | null)[] =>
  [...grid().querySelectorAll(':scope > [data-span]')].map((el) => el.getAttribute('data-span'))

beforeEach(() => {
  benchSampleRing.reset()
  benchSampleRing.ingest('scope', DEVICES, Date.now())
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'fa', at: 1 }])
    useDeviceStore.setState({
      devices: [{ device_ref: 'serial:ttyUSB0', headline: 'USB adapter' } as DetectedDeviceOut]
    })
  })
})

describe('BenchWindowGrid', () => {
  it('renders the specs in order with their spans, the add tile last', () => {
    render(withRealtime(<BenchWindowGrid {...props()} />))
    expect(spans()).toEqual(['3', '3', '2', '2', '3', '4', '2'])
    const windows = [...grid().querySelectorAll(':scope > [data-span]')]
    expect(windows.map((el) => el.getAttribute('data-kind'))).toEqual([
      'actuators',
      'imu',
      'scalar',
      'topology',
      'datacheck',
      'raw',
      null
    ])
    expect(windows[windows.length - 1]).toBe(screen.getByRole('button', { name: '+ Add' }))
  })

  it('gives each kind its window with its title and kind word', () => {
    render(withRealtime(<BenchWindowGrid {...props()} />))
    const words: [string, string][] = [
      ['Actuators · 2', 'actuators'],
      ['imu', 'imu'],
      ['load cell', 'sensor'],
      ['Topology', 'links'],
      ['Data check', 'checks'],
      ['Raw channels · 1', 'raw']
    ]
    for (const [title, word] of words) {
      const frame = screen.getByRole('region', { name: title })
      expect(within(frame).getByText(word, { selector: '.bench-window__kind' })).toBeInTheDocument()
    }
  })

  it('gives a single actuator its link, check and findings', () => {
    const specs = [spec(`part:${ELBOW}`, 'actuator', 3, [ELBOW]), spec('add', 'add', 2)]
    render(withRealtime(<BenchWindowGrid {...props({ specs })} />))
    const frame = screen.getByRole('region', { name: 'elbow · servo A' })
    expect(
      within(frame).getByText('50 Hz · 0 dropped · via USB adapter · clock unknown')
    ).toBeInTheDocument()
    expect(within(frame).getByRole('button', { name: 'Finding F1' })).toBeInTheDocument()
  })

  it('passes the open findings to the Data check window', () => {
    const specs = [spec('datacheck', 'datacheck', 3)]
    render(withRealtime(<BenchWindowGrid {...props({ specs })} />))
    const frame = screen.getByRole('region', { name: 'Data check' })
    expect(within(frame).getByRole('button', { name: 'Finding F1' })).toBeInTheDocument()
    expect(within(frame).getByText('No reference yet')).toBeInTheDocument()
  })
})

describe('BenchWindowGrid: camera and lidar parts', () => {
  const CAM_A = '00000000-0000-4000-8000-000000000021'
  const CAM_B = '00000000-0000-4000-8000-000000000022'
  const LIDAR = '00000000-0000-4000-8000-000000000023'
  const camera = (id: string, name: string, at: number): BenchPart => {
    const pv = view(id, name, [channel('frame', 'video'), channel('frame_rate')], [`usb:${id}`])
    // The status names a teammate's session carrying the part: the camera never uses it.
    return part('camera', at, { ...pv, status: { ...pv.status, session_id: 's-team' } })
  }
  const CAMERAS = [camera(CAM_A, 'front cam', 10), camera(CAM_B, 'rear cam', 11)]
  const LIDAR_PART = part('lidar', 12, view(LIDAR, 'lidar', [channel('lidar.closest_range')], []))
  const CAM_CHECK: PartCheck = { ...CHECK, part_id: CAM_A, channels: [] }
  const camProps = (specs: BenchWindowSpec[]): BenchWindowGridProps =>
    props({
      specs,
      parts: [...CAMERAS, LIDAR_PART],
      checks: { ...CHECKS, byPart: new Map([[CAM_A, CAM_CHECK]]) }
    })

  beforeEach(() => {
    cameraCalls.lone.length = 0
    cameraCalls.group.length = 0
  })

  it('a camera part renders CameraWindow with its part, the project and its check', () => {
    render(
      withRealtime(<BenchWindowGrid {...camProps([spec(`part:${CAM_A}`, 'camera', 2, [CAM_A])])} />)
    )
    expect(screen.getByText('camera window')).toBeInTheDocument()
    expect(cameraCalls.lone.at(-1)).toMatchObject({
      part: CAMERAS[0],
      span: 2,
      projectId: 'p1',
      check: CAM_CHECK
    })
  })

  // Ruling D1.1: the capture (pick, session, stream) is the camera host's, not the window's.
  it('hands a camera window no session and no email, though its status names a session', () => {
    render(
      withRealtime(<BenchWindowGrid {...camProps([spec(`part:${CAM_B}`, 'camera', 2, [CAM_B])])} />)
    )
    expect(cameraCalls.lone.at(-1)).toMatchObject({ part: CAMERAS[1] })
    expect(cameraCalls.lone.at(-1)).not.toHaveProperty('sessionId')
    expect(cameraCalls.lone.at(-1)).not.toHaveProperty('email')
  })

  it('a lidar part renders LidarWindow, which waits for a scan', () => {
    render(
      withRealtime(<BenchWindowGrid {...camProps([spec(`part:${LIDAR}`, 'lidar', 2, [LIDAR])])} />)
    )
    const frame = screen.getByRole('region', { name: 'lidar' })
    expect(frame).toHaveAttribute('data-kind', 'lidar')
    expect(within(frame).getByText(BENCH_COPY.lidar.noScan)).toBeInTheDocument()
  })

  it('two cameras render CamerasGroupWindow with one CameraWindowProps each', () => {
    render(
      withRealtime(
        <BenchWindowGrid {...camProps([spec('cameras', 'cameras', 4, [CAM_A, CAM_B])])} />
      )
    )
    expect(screen.getByText('cameras window')).toBeInTheDocument()
    expect(cameraCalls.lone).toEqual([])
    const group = cameraCalls.group.at(-1) as { cameras: unknown[]; span: number }
    expect(group.span).toBe(4)
    expect(group.cameras).toHaveLength(2)
    expect(group.cameras[0]).toMatchObject({ part: CAMERAS[0], projectId: 'p1', check: CAM_CHECK })
    expect(group.cameras[1]).toMatchObject({ part: CAMERAS[1], check: undefined })
  })
})

// P5B-09: the Data check's one quiet line reads the bench parts' own kinds (spec 1.2).
describe("BenchWindowGrid: the Data check's set-aside line", () => {
  it('draws one set-aside line in the Data check window for two cameras', () => {
    const cams = ['00000000-0000-4000-8000-000000000021', '00000000-0000-4000-8000-000000000022']
    const parts = cams.map((id, n) =>
      part('camera', 10 + n, view(id, `cam ${n}`, [channel('frame', 'video')], [`usb:${id}`]))
    )
    const byPart = new Map(cams.map((id) => [id, { ...CHECK, part_id: id, set_aside: 11 }]))
    const specs = [spec('datacheck', 'datacheck', 3)]
    const checks = { ...CHECKS, byPart }
    render(withRealtime(<BenchWindowGrid {...props({ specs, parts, checks })} />))
    const frame = screen.getByRole('region', { name: 'Data check' })
    expect(within(frame).getAllByText(BENCH_COPY.datacheck.setAsideCamera)).toHaveLength(1)
  })

  it('draws no set-aside line for an actuator bench', () => {
    const byPart = new Map([[ELBOW, { ...CHECK, set_aside: 2 }]])
    const specs = [spec('datacheck', 'datacheck', 3)]
    render(withRealtime(<BenchWindowGrid {...props({ specs, checks: { ...CHECKS, byPart } })} />))
    expect(screen.queryByText(/^Actuator checks don't apply/)).toBeNull()
  })
})

describe('BenchWindowGrid: the add tile, the no-twin line and what it does not draw', () => {
  it('opens the add menu from the add tile', () => {
    const handlers = { onAdd: vi.fn(), onPick: vi.fn(), onDerivedSeen: vi.fn() }
    render(
      withRealtime(<BenchWindowGrid {...props({ specs: [spec('add', 'add', 2)], handlers })} />)
    )
    fireEvent.click(screen.getByRole('button', { name: '+ Add' }))
    expect(handlers.onAdd).toHaveBeenCalledTimes(1)
  })

  it('draws the whole-bench add tile on an empty bench, and no no-twin line', () => {
    const specs = [{ ...spec('add', 'add', 6), empty: true }]
    render(withRealtime(<BenchWindowGrid {...props({ specs, parts: [] })} />))
    expect(screen.getByRole('button', { name: 'Add to the bench' })).toHaveAttribute(
      'data-span',
      '6'
    )
    expect(grid()).toHaveClass('bench-grid--empty')
    expect(grid().querySelector('.bench-notwin')).toBeNull()
  })

  it('spans the no-twin line over the grid', () => {
    render(withRealtime(<BenchWindowGrid {...props({ specs: [spec('add', 'add', 2)] })} />))
    const line = grid().querySelector(':scope > .bench-notwin')
    expect(line).not.toBeNull()
    expect(line).toHaveTextContent('these parts are not linked')
    expect(line).not.toHaveTextContent('later update')
  })

  it('draws nothing for a kind it does not know, or a part it has no view of', () => {
    const specs = [
      spec('run:r1', 'run', 6),
      spec('bogus', 'bogus' as BenchWindowKind, 2),
      spec('part:gone', 'scalar', 2, ['gone'])
    ]
    render(withRealtime(<BenchWindowGrid {...props({ specs })} />))
    expect(spans()).toEqual([])
    expect(screen.queryByRole('region')).toBeNull()
  })
})

describe('BenchWindowGrid: the twin, the retired scene and derived slots', () => {
  it('draws the twin window for a twin spec, with the twin read and the bench parts', () => {
    const twin = { roots: [{ name: 'Arm assembly' }] } as unknown as Twin
    const onJump = vi.fn()
    const handlers = { onAdd: vi.fn(), onPick: vi.fn(), onDerivedSeen: vi.fn(), onJump }
    const meshes = new Map()
    const reload = vi.fn()
    const given = { twin, meshes, teamBusy: true, findings: [FINDING], reload }
    const specs = [spec('twin', 'twin', 3, [], 9)]
    render(withRealtime(<BenchWindowGrid {...props({ specs, handlers, twin: given })} />))
    expect(screen.getByText('twin window of Arm assembly')).toBeInTheDocument()
    expect(twinCalls.at(-1)).toMatchObject({
      projectId: 'p1',
      twin,
      meshes,
      teamBusy: true,
      findings: [FINDING],
      parts: PARTS,
      span: 3,
      enteredAt: 9,
      onJump,
      // P8-21: a zero written or cleared on the twin reads the twin again.
      onZeroChanged: reload
    })
  })

  it('draws no twin window before the twin read has a root', () => {
    const specs = [spec('twin', 'twin', 3)]
    const empty = { roots: [] } as unknown as Twin
    const twin = { twin: empty, meshes: new Map(), teamBusy: false, findings: [] }
    const { unmount } = render(withRealtime(<BenchWindowGrid {...props({ specs, twin })} />))
    expect(screen.queryByText(/twin window/)).toBeNull()
    unmount()
    render(withRealtime(<BenchWindowGrid {...props({ specs })} />))
    expect(screen.queryByText(/twin window/)).toBeNull()
  })

  it('draws nothing for a stored scene item: the Scene window is retired', () => {
    render(withRealtime(<BenchWindowGrid {...props({ specs: [spec('scene', 'scene', 3)] })} />))
    expect(spans()).toEqual([])
    expect(screen.queryByText('scene panel')).toBeNull()
  })

  it('reports a derived window with no stored slot once', () => {
    const onDerivedSeen = vi.fn()
    const handlers = { onAdd: vi.fn(), onPick: vi.fn(), onDerivedSeen }
    const unslotted = [
      spec('topology', 'topology', 2, [], Number.POSITIVE_INFINITY),
      spec('datacheck', 'datacheck', 3, [], 7)
    ]
    const { rerender } = render(
      withRealtime(<BenchWindowGrid {...props({ specs: unslotted, handlers })} />)
    )
    rerender(withRealtime(<BenchWindowGrid {...props({ specs: [...unslotted], handlers })} />))
    expect(onDerivedSeen).toHaveBeenCalledTimes(1)
    expect(onDerivedSeen).toHaveBeenCalledWith('topology')
  })
})

// P10 review round 1: the Topology window's video line reads the robot's encoder CPU off the
// kept session list's stream rows, which the grid hands it (a row that does not decode, none).
const ORIN = '11111111-1111-4111-8111-111111111111'
const ORIN_LINK: SessionLink = {
  ...LINK,
  source: 'ssh:SHA256:orin',
  device_ref: 'ssh:SHA256:orin',
  label: 'Jetson Orin',
  carrier: 'udp',
  brain_id: ORIN,
  facts: {
    late: 0,
    rejected: 0,
    fallback_reason: null,
    error: null,
    encoders: ['x264'],
    via_brain_id: null
  }
}
const orinRow = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  stream_id: '00000000-0000-4000-8000-0000000000b1',
  part_id: '00000000-0000-4000-8000-000000000051',
  device_id: '/image',
  kind: 'video',
  codec: 'avc1.42E01F',
  width: 1280,
  height: 720,
  fps: 30,
  producer: 'robot-computer',
  brain_id: ORIN,
  encoder: 'x264',
  encoder_cpu_pct: 35,
  status: 'live',
  started_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  end_reason: null,
  units: 0,
  bytes: 0,
  ...over
})
function keepRows(projectId: string, rows: unknown[]): void {
  const sessions = [
    { id: 's1', provider: 'hardware', status: 'active', streams: rows } as BenchSession
  ]
  act(() =>
    useBenchSessionListStore.setState({
      kept: { scope: { generation: 0, projectId, email: null }, sessions, readAt: 0 }
    })
  )
}
const showOrin = (): void => {
  const links: BenchLinkRow[] = [{ sessionId: 's1', mine: true, link: ORIN_LINK }]
  const specs = [spec('topology', 'topology', 2, [], 6)]
  render(withRealtime(<BenchWindowGrid {...props({ specs, links })} />))
}

describe("BenchWindowGrid: the Topology window's robot encoder CPU", () => {
  afterEach(() => act(() => useBenchSessionListStore.setState({ kept: null })))

  it("shows the encoder's CPU on the robot from the kept stream rows", () => {
    keepRows('p1', [orinRow()])
    showOrin()
    expect(screen.getByText('video: x264 (software) · 35% CPU on the robot')).toBeInTheDocument()
  })

  it('draws the bare video line for a row that does not decode, and does not crash', () => {
    keepRows('p1', [orinRow({ codec: 'vp9' })])
    showOrin()
    expect(screen.getByText('video: x264 (software)')).toBeInTheDocument()
  })

  it("reads no rows of another project's kept list", () => {
    keepRows('p2', [orinRow()])
    showOrin()
    expect(screen.getByText('video: x264 (software)')).toBeInTheDocument()
  })
})
