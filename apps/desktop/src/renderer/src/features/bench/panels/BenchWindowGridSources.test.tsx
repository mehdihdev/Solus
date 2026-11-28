// SOLUSDEV-330 P2 fixes: what the grid hands its windows. Findings that were not read never let a
// window say `in range` or `Rate steady` (entry 23, I2); Data check speaks of the bench's own parts
// (entry 24) and of a checks read that failed (entry 49, I9); Raw channels lists the devices the
// screen hands it (entry 44, I4) at their links' rates (entry 5); the grid keeps its own mount
// time, so a window enters once (entry 43, I6).
import { act, render, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import type {
  BenchPart,
  BenchWindowKind,
  BenchWindowSpec,
  PartView,
  SessionLink
} from '../benchScreen.types'
import type { CheckReference, PartCheck, SessionChecks } from '../data/benchChecksApi'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { benchSampleRing } from '../data/benchSampleRing'
import type { BenchChecks } from '../data/useBenchChecks'
import { BenchWindowGrid, type BenchWindowGridProps } from './BenchWindowGrid'

vi.mock('../scene/ScenePanel', () => ({ ScenePanel: () => <p>scene panel</p> }))

const ELBOW = '00000000-0000-4000-8000-000000000012'
const IMU = '00000000-0000-4000-8000-000000000014'
const ROOT = '00000000-0000-4000-8000-000000000010'
const ELBOW_DEVICE = 'serial:ttyUSB0/elbow'

const view = (id: string, name: string, extra: Partial<PartView> = {}): PartView => ({
  entity_id: id,
  name,
  model: null,
  root_id: ROOT,
  robot_id: ROOT,
  robot_name: 'arm',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [id === ELBOW ? ELBOW_DEVICE : 'serial:ttyACM0'],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: 's1' },
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})
const ELBOW_VIEW = view(ELBOW, 'elbow', {
  channels: [
    {
      name: 'elbow.position',
      unit: 'deg',
      display: 'angle',
      range: null,
      role: null,
      declared: true,
      live: true
    }
  ],
  limits: [
    {
      slot: 'limit',
      quantity: 'position',
      channel: null,
      lo: -90,
      hi: 90,
      hz: null,
      unit: 'deg',
      source: 'config'
    }
  ]
})
const part = (pv: PartView, kind: BenchPart['kind'], addedAt = 1): BenchPart => ({
  partId: pv.entity_id,
  itemId: ROOT,
  addedAt,
  kind,
  view: pv
})
// The shape the server marks judged: one channel named, with its quantity.
const reference = (slot: CheckReference['slot']): CheckReference => ({
  channel: 'elbow.position',
  quantity: 'position',
  slot,
  source: 'config',
  judged: true
})
const partCheck = (partId: string, references: CheckReference[]): PartCheck => ({
  part_id: partId,
  root_id: ROOT,
  channels: [{ name: 'elbow.position', unit: 'deg' }],
  references,
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
})
const sessionChecks = (parts: PartCheck[]): SessionChecks => ({
  session_id: 's1',
  parts,
  assessed_at: '2026-11-19T10:00:00Z',
  truncated: false
})
const checksOf = (byPart: PartCheck[], extra: Partial<BenchChecks> = {}): BenchChecks => ({
  bySession: new Map([['s1', sessionChecks(byPart)]]),
  byPart: new Map(byPart.map((c) => [c.part_id, c])),
  assessed: true,
  failed: false,
  ...extra
})
const JUDGED = checksOf([partCheck(ELBOW, [reference('limit'), reference('rate')])])

const link = (source: string, rate: number | null): SessionLink => ({
  source,
  device_ref: source,
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: rate,
  packets: 0,
  dropped: 0,
  lost_pct: 0,
  last_at: null,
  // A raw row's rate is the device's own unresolved row (bench-sessions.md §7).
  resolved: false,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null
})
const row = (l: SessionLink): BenchLinkRow => ({ sessionId: 's1', mine: true, link: l })

const point = (value: number): { timestamp: string; value: number } => ({
  timestamp: new Date().toISOString(),
  value
})
const ELBOW_STREAM: BenchDeviceRecent = {
  device_id: ELBOW_DEVICE,
  resolved_entity_id: ELBOW,
  signals: [{ signal: 'elbow.position', points: [point(1), point(2)] }]
}
const raw = (id: string): BenchDeviceRecent => ({
  device_id: id,
  resolved_entity_id: null,
  signals: [{ signal: 'a0', points: [point(512)] }]
})

const spec = (kind: BenchWindowKind, partIds: string[] = []): BenchWindowSpec => ({
  key: partIds.length > 0 ? `part:${partIds[0]}` : kind,
  kind,
  base: 3,
  span: 3,
  partIds,
  slotAt: 1
})

const realtime = (devices: BenchDeviceRecent[]): BenchRealtimeData => ({
  project: 'p1',
  ready: true,
  blocked: false,
  clock: 0,
  devices,
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
})

function grid(extra: Partial<BenchWindowGridProps>, devices: BenchDeviceRecent[] = []): ReactNode {
  return (
    <BenchRealtimeContext.Provider value={realtime(devices)}>
      <BenchWindowGrid
        projectId="p1"
        specs={[spec('actuator', [ELBOW]), spec('datacheck')]}
        parts={[part(ELBOW_VIEW, 'actuator')]}
        links={[]}
        checks={JUDGED}
        findingsByPart={new Map()}
        picks={{}}
        handlers={{ onAdd: vi.fn(), onPick: vi.fn(), onDerivedSeen: vi.fn() }}
        {...extra}
      />
    </BenchRealtimeContext.Provider>
  )
}

const elbow = (): HTMLElement => screen.getByRole('region', { name: 'elbow' })
const dataCheck = (): HTMLElement => screen.getByRole('region', { name: 'Data check' })

beforeEach(() => {
  benchSampleRing.reset()
  benchSampleRing.ingest('scope', [ELBOW_STREAM], Date.now())
})

describe('BenchWindowGrid: findings that were not read', () => {
  it.each(['unavailable', 'loading'] as const)(
    'with the findings %s, no window says in range or Rate steady',
    (status) => {
      render(grid({ findingsStatus: status }, [ELBOW_STREAM]))
      expect(within(elbow()).getByText('position · not checked yet')).toBeInTheDocument()
      expect(screen.queryByText('position · in range')).toBeNull()
      expect(within(dataCheck()).getByText('Rate not checked')).toBeInTheDocument()
      expect(screen.queryByText('Rate steady')).toBeNull()
    }
  )

  it('with the findings read, a judged fresh part is in range and the rate steady', () => {
    render(grid({ findingsStatus: 'ready' }, [ELBOW_STREAM]))
    expect(within(elbow()).getByText('position · in range')).toBeInTheDocument()
    expect(within(dataCheck()).getByText('Rate steady')).toBeInTheDocument()
  })

  it('reads an absent status as ready', () => {
    render(grid({}, [ELBOW_STREAM]))
    expect(within(elbow()).getByText('position · in range')).toBeInTheDocument()
  })
})

describe('BenchWindowGrid: Data check speaks of the bench’s own parts', () => {
  const imuOnly = {
    specs: [spec('datacheck')],
    parts: [part(view(IMU, 'imu'), 'imu')]
  }

  it('says nothing arrived for a bench part that was never assessed', () => {
    render(grid({ ...imuOnly, checks: checksOf([partCheck(ELBOW, [])]) }))
    expect(
      within(dataCheck()).getByText('Nothing has arrived yet, so nothing can be checked.')
    ).toBeInTheDocument()
    expect(screen.queryByText(/There is no expected value/)).toBeNull()
    expect(screen.queryByText('Rate not checked')).toBeNull()
  })

  it('keeps the no-reference sentence for a bench part assessed with no reference', () => {
    render(grid({ ...imuOnly, checks: checksOf([partCheck(IMU, [])]) }))
    expect(within(dataCheck()).getByText(/There is no expected value/)).toBeInTheDocument()
  })

  it('says the checks could not be read when the read failed', () => {
    const failed: BenchChecks = {
      bySession: new Map(),
      byPart: new Map(),
      assessed: false,
      failed: true
    }
    render(grid({ ...imuOnly, checks: failed }))
    expect(within(dataCheck()).getByText('The checks could not be read.')).toBeInTheDocument()
    expect(screen.queryByText(/Nothing has arrived yet/)).toBeNull()
  })
})

describe('BenchWindowGrid: Raw channels', () => {
  it('lists the devices it is handed, not every device of the realtime source', () => {
    const devices = [ELBOW_STREAM, raw('serial:ttyACM0'), raw('serial:ttyACM9')]
    benchSampleRing.ingest('scope', devices, Date.now())
    render(grid({ specs: [spec('raw')], rawDevices: [raw('serial:ttyACM0')] }, devices))
    const window = screen.getByRole('region', { name: 'Raw channels · 1' })
    expect(within(window).getByText('serial:ttyACM0 · a0')).toBeInTheDocument()
    expect(within(window).queryByText(/ttyACM9/)).toBeNull()
  })

  it('lists every raw device of the realtime source with no devices handed', () => {
    const devices = [raw('serial:ttyACM0'), raw('serial:ttyACM9')]
    render(grid({ specs: [spec('raw')] }, devices))
    expect(screen.getByRole('region', { name: 'Raw channels · 2' })).toBeInTheDocument()
  })

  it('reads each row at the rate its link counted', () => {
    const devices = [raw('serial:ttyACM0')]
    benchSampleRing.ingest('scope', devices, Date.now())
    const links = [row(link('serial:ttyACM0', 50))]
    render(grid({ specs: [spec('raw')], links }, devices))
    expect(screen.getByText('512 · 50 Hz')).toHaveClass('bench-raw__reading')
  })
})

describe('BenchWindowGrid: a window enters once', () => {
  const T = Date.UTC(2026, 10, 19, 10, 0, 0)
  const specs = (ids: string[]): BenchWindowSpec[] => ids.map((id) => spec('scalar', [id]))
  const scalar = (id: string, name: string, addedAt: number): BenchPart =>
    part(view(id, name), 'scalar', addedAt)
  const entered = (name: string): boolean =>
    screen.getByRole('region', { name }).classList.contains('bench-window--enter')

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(T)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('animates a part added while the grid shows, and none when the grid comes back', () => {
    const stored = scalar(IMU, 'imu', T - 60_000)
    const { rerender, unmount } = render(grid({ specs: specs([IMU]), parts: [stored] }))
    expect(entered('imu')).toBe(false)
    vi.setSystemTime(T + 1_000)
    const added = scalar(ELBOW, 'elbow', T + 1_000)
    rerender(grid({ specs: specs([IMU, ELBOW]), parts: [stored, added] }))
    expect(entered('elbow')).toBe(true)
    unmount()
    vi.setSystemTime(T + 5_000)
    act(() => {
      render(grid({ specs: specs([IMU, ELBOW]), parts: [stored, added] }))
    })
    expect(entered('elbow')).toBe(false)
    expect(entered('imu')).toBe(false)
  })
})
