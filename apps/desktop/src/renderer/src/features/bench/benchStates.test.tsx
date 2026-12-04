// SOLUSDEV-330 P2-21: the eight states of the design, as P2 draws them (docs/wireflows/
// live-bench.md §12), and a finding's tag in every place the bench shows the finding (§10).
// The fixed strings come from `BENCH_COPY`; each state compares them with the doc file's text,
// so the copy and the wireflow cannot drift apart unnoticed.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import type { Finding } from '../../lib/api/findings'
import type { BenchSession } from '../../lib/api/resources'
import * as resources from '../../lib/api/resources'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { workspaceSessionGeneration } from '../graph/workspaceSession'
import { SolChat } from '../sol/SolChat'
import * as solApi from '../sol/solApi'
import { resetSolChatSessions } from '../sol/solChatStore'
import { useSolSessionStore } from '../sol/solSessionStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import type { PartView, PartViewChannel } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore, type BenchItemInput } from './layout/benchLayoutStore'
import { useCameraHostStore } from './media/cameraHostStore'
import { ShellCameraHost } from './media/ShellCameraHost'
import type { RunDetail } from './runs/runsApi'
import { sessionLine } from './sessions/recordedSessionModel'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
vi.mock('../sol/solApi', async (importOriginal) => ({
  ...(await importOriginal<typeof solApi>()),
  listSolConfirmations: vi.fn(async () => []),
  listSolTurns: vi.fn(async () => []),
  createSolConversation: vi.fn(),
  streamSolMessage: vi.fn()
}))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof resources>()),
  classifyQuery: vi.fn(() => new Promise(() => undefined))
}))
vi.mock('../sol/ProcessStrip', () => ({ ProcessStrip: () => null }))

const DOC = fs.readFileSync(
  path.resolve(
    path.dirname(fileURLToPath(import.meta.url)),
    '../../../../../../../docs/wireflows/live-bench.md'
  ),
  'utf8'
)
/** The row of state `n` in the table of §12, as one line of the doc. */
function stateRow(n: number): string {
  const table = DOC.slice(DOC.indexOf('## 12. The eight states'), DOC.indexOf('## 13. Motion'))
  const row = table.split('\n').find((line) => new RegExp(`^\\|\\s*${n}\\s*\\|`).test(line))
  if (!row) throw new Error(`live-bench.md has no row for state ${n}`)
  return row.replace(/\s+/g, ' ')
}

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)
const SEP = ' · '
const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const ARM = uuid(10)
const [SHOULDER, ELBOW, WRIST, IMU, CAM, LIDAR] = [11, 12, 13, 14, 15, 16].map(uuid)
const SESSION_ID = uuid(100)
const RUN_ID = uuid(200)
const FINDING_ID = uuid(300)
const BOARD = 'usb'

type Display = PartViewChannel['display']
const channel = (name: string, display: Display = 'plot'): PartViewChannel => ({
  name,
  unit: null,
  display,
  range: null,
  role: null,
  declared: true,
  live: false
})
/** A lone part: its own root, on no robot. */
const lone = (id: string, name: string, channels: PartViewChannel[]): PartView => ({
  entity_id: id,
  name,
  model: null,
  root_id: id,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: false,
  plain: false,
  device_keys: [`${BOARD}/${name}`],
  channels,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
/** The same part as one of a robot's. */
const ofRobot = (
  view: PartView,
  robot: string,
  group: PartView['subassembly'] = null
): PartView => ({
  ...view,
  root_id: ARM,
  robot_id: ARM,
  robot_name: robot,
  robot_in_graph: true,
  in_graph: true,
  subassembly: group
})
const actuator = (id: string, name: string): PartView =>
  lone(id, name, [channel(`${name}.position`, 'angle'), channel(`${name}.current`)])
const IMU_VIEW = lone(IMU, 'imu', [channel('imu.roll'), channel('imu.pitch'), channel('imu.yaw')])
const ELBOW_VIEW = actuator(ELBOW, 'elbow')
const ARM_PARTS: PartView[] = [
  actuator(SHOULDER, 'shoulder'),
  ELBOW_VIEW,
  actuator(WRIST, 'wrist'),
  IMU_VIEW,
  lone(CAM, 'wrist_cam', [channel('wrist_cam.image', 'video')]),
  lone(LIDAR, 'lidar', [channel('lidar.scan', 'scan')])
]

const LINK = {
  source: BOARD,
  device_ref: 'serial:ttyUSB0',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 100,
  packets: 10,
  dropped: 0,
  lost_pct: 0,
  last_at: '2026-11-18T10:00:00Z',
  resolved: true
}
const session = (partIds: string[], extra: Partial<BenchSession> = {}): BenchSession => ({
  id: SESSION_ID,
  mode: 'real',
  provider: 'parts',
  status: 'active',
  link: 'streaming',
  label: 'bench',
  created_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 1, unresolved: 0 },
  last_summary: null,
  subject: { kind: 'parts', root_id: null, name: 'bench', part_ids: partIds },
  part_ids: partIds,
  links: [LINK],
  mine: true,
  started_via: 'bench',
  recording: null,
  ...extra
})

const RUN = {
  id: RUN_ID,
  robot_id: null,
  session_id: SESSION_ID,
  name: 'pick and place',
  origin: 'live',
  status: 'completed',
  started_at: '2026-11-17T10:00:00Z',
  ended_at: '2026-11-17T10:03:00Z',
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
}
const MANIFEST = {
  schema_version: 1,
  robot_id: null,
  started_at: RUN.started_at,
  packets: [
    { device_id: 'usb/imu', timestamp: RUN.started_at, values: { roll: 1 }, units: { roll: 'deg' } }
  ],
  sensors: [],
  parts: [{ entity_id: IMU, name: 'imu', device_id: 'usb/imu' }],
  snapshots: []
}
const FINDING: Finding = {
  id: FINDING_ID,
  rule_id: 'over_current',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'elbow draws more than its rating',
  explanation: '',
  detail: null,
  robot_id: ARM,
  subjects: [ELBOW],
  evidence: {},
  count: 1,
  first_seen: '2026-11-18T10:00:00+00:00',
  last_seen: '2026-11-18T10:00:00+00:00',
  matrix_cell: null,
  domain: 'electrical',
  dismissed_until: null,
  created_at: '',
  updated_at: ''
}

interface Bench {
  sessions: BenchSession[]
  parts: PartView[]
  runs: unknown[]
  findings: Finding[]
}
let bench: Bench

type RequestOptions = { method?: string } | undefined

function runsAnswer(called: string, post: boolean): unknown {
  if (post) {
    bench.runs = [RUN]
    return RUN
  }
  if (called.endsWith('/findings')) return { findings: [], insufficient: [] }
  if (called.includes('/bench/runs?')) return { runs: bench.runs, next_cursor: null }
  return { summary: RUN, manifest: MANIFEST }
}

function answer(called: string, options: RequestOptions): unknown {
  if (called.includes('/bench/part-views')) return { parts: bench.parts, complete: true }
  if (called.endsWith('/bench/sessions')) return bench.sessions
  if (called.endsWith('/checks'))
    return { session_id: SESSION_ID, parts: [], assessed_at: null, truncated: false }
  if (called.includes('/bench/runs')) return runsAnswer(called, options?.method === 'POST')
  if (called.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (called.includes('/bench/device-recent')) return { devices: [] }
  return []
}

function open(items: BenchItemInput[], given: Partial<Bench> = {}): HTMLElement {
  bench = { ...bench, ...given }
  useBenchLayoutStore.getState().addItems(items, 'menu')
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  return render(
    <>
      <ShellCameraHost />
      <BenchScreen />
    </>
  ).container
}

/** One fresh sample of a part's signal, as the bench's one realtime source would hand it over. */
function stream(deviceId: string, signal: string): void {
  const auth = useAuthStore.getState()
  const scope = [PROJECT, `${auth.status}:${auth.user?.email ?? ''}`, workspaceSessionGeneration()]
  const points = [{ timestamp: new Date().toISOString(), value: 1 }]
  const device = { device_id: deviceId, resolved_entity_id: null, signals: [{ signal, points }] }
  act(() => benchSampleRing.ingest(JSON.stringify(scope), [device], Date.now()))
}

const checksRead = (): number =>
  requestMock.mock.calls.filter(([called]) => called.endsWith('/checks')).length
const windowNamed = (name: string): Promise<HTMLElement> => screen.findByRole('region', { name })
const text = (root: ParentNode, selector: string): string | null =>
  root.querySelector(selector)?.textContent ?? null
/** The header's line as the design writes it: the parts of it that are drawn, joined by dots. */
function headerLine(container: HTMLElement): string {
  const parts = ['.bench-picker__label', '.bench-status-chip', '.bench-findings-chip__button']
  const timer = screen.queryByRole('timer')?.textContent ?? null
  return [...parts.map((selector) => text(container, selector)), timer]
    .filter((part): part is string => part !== null)
    .join(SEP)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  useCameraHostStore.getState().reset()
  benchSampleRing.reset()
  resetSolChatSessions()
  useSolSessionStore.setState({ streaming: false, conversationByProject: {} })
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  bench = { sessions: [], parts: [IMU_VIEW, ELBOW_VIEW], runs: [], findings: [] }
  requestMock.mockImplementation(
    async (called: string, options?: unknown) => answer(called, options as RequestOptions) as never
  )
  pageMock.mockImplementation(
    async () => ({ data: bench.findings, meta: { has_next: false, next_cursor: null } }) as never
  )
})

describe('the eight states: 1 to 4, word for word', () => {
  it('1. Empty: the whole bench is one add button, the sessions bar is empty', async () => {
    const container = open([])
    const whole = await screen.findByRole('button', { name: BENCH_COPY.empty.title })
    expect(whole).toHaveAccessibleDescription(BENCH_COPY.empty.sub)
    expect(container.querySelectorAll('.bench-grid > *')).toHaveLength(1)
    expect(await screen.findByText(BENCH_COPY.sessions.empty)).toBeInTheDocument()

    expect(stateRow(1)).toContain(`"${BENCH_COPY.empty.title}"`)
    expect(stateRow(1)).toMatch(/\| whole \|$/)
  })

  it('2. Add menu open: the menu, over the empty bench', async () => {
    const container = open([])
    fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.empty.title }))
    const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
    expect(container.querySelector('.bench-add-menu__scrim')).toBeInTheDocument()
    expect(container.querySelector('.bench-grid--empty')).toBeInTheDocument()
    const { groups, search, onboard } = BENCH_COPY.menu
    expect(within(menu).getByPlaceholderText(search)).toHaveFocus()
    const shown = [groups.notInGraph, groups.workspace, groups.recordings, onboard]
    for (const words of shown) expect(within(menu).getByText(words)).toBeInTheDocument()

    expect(stateRow(2)).toContain('The menu above, over the empty bench.')
    for (const words of [BENCH_COPY.menu.title, search, groups.inGraph, ...shown])
      expect(DOC).toContain(`\`${words}\``)
  })

  it('3. One sensor: its window, Data check, one add tile and the no-twin line', async () => {
    const container = open([{ id: IMU, kind: 'part' }], { sessions: [session([IMU])] })
    await windowNamed('imu')
    stream('usb/imu', 'imu.roll')
    await waitFor(() => expect(headerLine(container)).toBe(`imu${SEP}${BENCH_COPY.status.live(1)}`))
    expect(await windowNamed(BENCH_COPY.window.titles.datacheck)).toBeInTheDocument()
    expect(container.querySelectorAll('.bench-add-tile')).toHaveLength(1)
    expect(screen.getByText(BENCH_COPY.noTwin.one)).toBeInTheDocument()
    // P2 draws more than the design here: the Topology window, once the link is live.
    expect(await windowNamed(BENCH_COPY.window.titles.topology)).toBeInTheDocument()
    expect(container.querySelectorAll('.bench-window')).toHaveLength(3)

    expect(stateRow(3)).toContain(`"${headerLine(container)}"`)
    expect(stateRow(3)).toContain('plus the Topology window once the link is live')
    expect(DOC).toContain(BENCH_COPY.noTwin.one)
  })

  it('4. One actuator added: its window with the signal select, the IMU, Topology', async () => {
    const items: BenchItemInput[] = [
      { id: ELBOW, kind: 'part' },
      { id: IMU, kind: 'part' }
    ]
    const container = open(items, { sessions: [session([ELBOW, IMU])] })
    const elbow = await windowNamed('elbow')
    stream('usb/elbow', 'elbow.position')
    stream('usb/imu', 'imu.roll')
    await waitFor(() =>
      expect(headerLine(container)).toBe(`elbow and imu${SEP}${BENCH_COPY.status.live(2)}`)
    )
    expect(elbow).toHaveAttribute('data-kind', 'actuator')
    const select = within(elbow).getByRole('combobox', {
      name: BENCH_COPY.window.signalFor('elbow')
    })
    expect(
      within(select)
        .getAllByRole('option')
        .map((option) => option.textContent)
    ).toEqual(['Position', 'Current'])
    expect(await windowNamed('imu')).toHaveAttribute('data-kind', 'imu')
    expect(await windowNamed(BENCH_COPY.window.titles.topology)).toBeInTheDocument()
    // P2 draws more than the design here: the Data check window.
    expect(await windowNamed(BENCH_COPY.window.titles.datacheck)).toBeInTheDocument()

    expect(stateRow(4)).toContain(`"${headerLine(container)}"`)
    expect(stateRow(4)).toContain('plus the Data check window')
  })
})

describe('the eight states: 5 and 6, the header line', () => {
  const arm = (group?: (view: PartView) => PartView['subassembly']): PartView[] =>
    ARM_PARTS.map((view) => ofRobot(view, 'Rover arm', group?.(view) ?? null))
  const recording = (secondsAgo: number): BenchSession['recording'] => ({
    run_id: RUN_ID,
    started_at: new Date(Date.now() - secondsAgo * 1000 - 400).toISOString()
  })

  it('5. An arm: `Rover arm · Live · 6 parts · 1 finding · REC 00:42`', async () => {
    const container = open([{ id: ARM, kind: 'robot' }], {
      parts: arm(),
      sessions: [
        session(
          ARM_PARTS.map((view) => view.entity_id),
          { recording: recording(42) }
        )
      ],
      findings: [FINDING]
    })
    await windowNamed(BENCH_COPY.window.titles.actuators(3))
    stream('usb/elbow', 'elbow.position')
    const line = ['Rover arm', BENCH_COPY.status.live(6), BENCH_COPY.findings.chip(1), 'REC 00:42']
    await waitFor(() => expect(headerLine(container)).toBe(line.join(SEP)))
    expect(BENCH_COPY.record.timer(42)).toBe('REC 00:42')
    expect(stateRow(5)).toContain(`"${line.join(SEP)}"`)
    expect(stateRow(5)).toContain('Twin of Arm assembly (gripper design only') // BenchScreen.twin

    // The camera part has its window (no camera is picked in jsdom: the pick prompt) and the
    // lidar part its window, which waits for a scan (P5; live lidar is P6).
    expect(await windowNamed('imu')).toBeInTheDocument()
    const cam = await windowNamed('wrist_cam')
    expect(cam).toHaveAttribute('data-kind', 'camera')
    expect(within(cam).getByText(BENCH_COPY.camera.pickTitle)).toBeInTheDocument()
    const lidar = await windowNamed('lidar')
    expect(lidar).toHaveAttribute('data-kind', 'lidar')
    expect(within(lidar).getByText(BENCH_COPY.lidar.noScan)).toBeInTheDocument()
    expect(stateRow(5)).toContain(
      'a camera window per camera (it asks for a camera on this computer) and a lidar window that waits for data (P6)'
    )
    fireEvent.click(screen.getByRole('button', { name: /^Rover arm/ }))
    // Every part reads the same word, so the robot's row reads it too and opens to its parts.
    fireEvent.click(screen.getByRole('button', { name: 'Connected', expanded: false }))
    expect(screen.queryByText(/arrive on the bench in a later update/)).not.toBeInTheDocument()
  })

  it('6. The whole robot: `Rover (whole robot) · Live · 14 parts · 3 findings · REC 03:10`', async () => {
    const groups = [
      { id: uuid(31), name: 'Arm' },
      { id: uuid(32), name: 'Base' }
    ]
    const parts = arm((view) => groups[view.entity_id === IMU ? 1 : 0]).map((view) => ({
      ...view,
      robot_name: 'Rover'
    }))
    const container = open([{ id: ARM, kind: 'robot' }], {
      parts,
      sessions: [
        session(
          parts.map((view) => view.entity_id),
          { recording: recording(190) }
        )
      ]
    })
    await windowNamed(BENCH_COPY.window.titles.actuators(3))
    stream('usb/elbow', 'elbow.position')
    const whole = BENCH_COPY.picker.wholeRobot('Rover')
    await waitFor(() =>
      expect(headerLine(container)).toBe([whole, BENCH_COPY.status.live(6), 'REC 03:10'].join(SEP))
    )
    const drawn = [
      whole,
      BENCH_COPY.status.live(14),
      BENCH_COPY.findings.chip(3),
      BENCH_COPY.record.timer(190)
    ]
    expect(stateRow(6)).toContain(`"${drawn.join(SEP)}"`)
    expect(stateRow(6)).toContain('Topology rows are named by the board and grouped by computer')
  })
})

describe('the eight states: 7 and 8, the session view', () => {
  /** What P4 draws of a recorded session in the grid's place: the session view (§11a). */
  async function expectSessionView(container: HTMLElement): Promise<void> {
    const view = await screen.findByRole('region', { name: 'pick and place' })
    expect(view).toHaveClass('recorded-session')
    const detail = { summary: RUN, manifest: MANIFEST } as unknown as RunDetail
    expect(await within(view).findByText(sessionLine(detail, new Date()))).toBeInTheDocument()
    expect(
      within(view).getByRole('region', { name: BENCH_COPY.session.whatHappened })
    ).toBeInTheDocument()
    expect(
      within(view).getByRole('region', { name: BENCH_COPY.session.findings(0) })
    ).toHaveTextContent(BENCH_COPY.session.noFindings)
    expect(within(view).getByRole('region', { name: BENCH_COPY.session.timeline })).toBeVisible()
    // The live windows are not drawn while a session is open; no file is opened here (P6).
    expect(container.querySelectorAll('.bench-window')).toHaveLength(0)
    expect(container.querySelector('input[type="file"]')).toBeNull()
  }

  it('7. Session stopped: the bench stays live, a chip appears, the chip opens the session', async () => {
    const container = open([{ id: IMU, kind: 'part' }], {
      sessions: [session([IMU], { recording: { run_id: RUN_ID, started_at: RUN.started_at } })]
    })
    await windowNamed('imu')
    expect(await screen.findByText(BENCH_COPY.sessions.empty)).toBeInTheDocument()
    fireEvent.click((await screen.findByRole('timer')).closest('button') as HTMLElement)

    const chip = await screen.findByRole('button', { name: /pick and place/ })
    expect(screen.getByRole('region', { name: 'imu' })).toBeInTheDocument()
    expect(text(container, '.bench-header__run')).toBeNull()
    expect(stateRow(7)).toContain(
      'The bench stays live when a recording stops; a new chip appears in the sessions bar; clicking it opens the session view'
    )
    fireEvent.click(chip)
    await expectSessionView(container)
    expect(text(container, '.bench-header__run')).toBe(BENCH_COPY.status.run('pick and place'))

    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    expect(await windowNamed('imu')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'pick and place' })).toBeNull()
  })

  it('8. A past session: opening one from the menu opens the session view', async () => {
    const container = open([], { runs: [RUN] })
    fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.empty.title }))
    const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
    // The MCAP row of the menu is an action row with its own Open: P6 opens files.
    const { menuRow } = BENCH_COPY.recording
    expect(within(menu).getByText(menuRow.title)).toBeInTheDocument()
    expect(within(menu).getByText(menuRow.sub)).toBeInTheDocument()
    expect(within(menu).queryByText(/not available yet/)).toBeNull()
    const openFile = `${menuRow.open} ${menuRow.title}`
    expect(within(menu).getByRole('button', { name: openFile })).toBeInTheDocument()
    // P9-17: the Simulation row is an action row too: it only opens the Workspace's node.
    const sim = BENCH_COPY.menu.sim
    expect(within(menu).getByText(sim.title)).toBeInTheDocument()
    expect(within(menu).getByText(sim.sub)).toBeInTheDocument()
    expect(within(menu).queryByText(/Simulation scenes and tests · coming/)).toBeNull()
    expect(
      within(menu).getByRole('button', { name: `${sim.open} ${sim.title}` })
    ).toBeInTheDocument()
    fireEvent.click(await within(menu).findByRole('button', { name: BENCH_COPY.menu.open }))

    expect(screen.queryByRole('dialog')).toBeNull()
    await expectSessionView(container)
  })
})

describe('the eight states: 8, a recording opened from a file (P6)', () => {
  it('8. Replaying a recording: File · <name>, This recording, Raw channels, the scrubber', async () => {
    bench = { ...bench, parts: [IMU_VIEW, ELBOW_VIEW], runs: [BAG_RUN] }
    requestMock.mockImplementation(
      async (called: string, options?: unknown) =>
        bagAnswer(called, options as RequestOptions) as never
    )
    const container = open([])
    fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.empty.title }))
    const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
    fireEvent.click(await within(menu).findByRole('button', { name: BENCH_COPY.menu.open }))

    const view = await screen.findByRole('region', { name: BAG_RUN.name })
    const { recording } = BENCH_COPY
    expect(
      await within(view).findByRole('heading', { name: recording.window.title })
    ).toBeInTheDocument()
    // The header: `File · bench_sqlite.db3`, beside the recording's findings chip.
    await waitFor(() =>
      expect(text(container, '.bench-header__file')).toBe(recording.headerFile('bench_sqlite.db3'))
    )
    expect(text(container, '.bench-findings-chip__button')).toBe(BENCH_COPY.findings.chip(1))
    // This recording: its file, its 8 topics (10 channels) and what it mapped, outside Solus.
    expect(within(view).getByText(recording.window.mapped(8, 2))).toBeInTheDocument()
    expect(within(view).getByText(recording.window.outside)).toBeInTheDocument()
    expect(within(view).getByText(recording.window.noPart)).toBeInTheDocument()
    // Raw channels: every channel with no part (8 of the 10).
    expect(within(view).getByRole('heading', { name: recording.raw.title(8) })).toBeInTheDocument()
    // The scrubber, over the recording's 12 s, and the part windows of the mapped parts, on open.
    const scrubber = within(view).getByRole('slider', { name: recording.scrubber.label })
    expect(scrubber).toHaveAttribute('aria-valuemax', '12000')
    expect(within(view).getByText(recording.scrubber.at('00:00', '00:12'))).toBeInTheDocument()
    expect(within(view).getByText(recording.scrubber.marks)).toBeInTheDocument()
    const bar = view.querySelector('.run-scrubber') as HTMLElement
    const mark = within(bar).getByRole('button', { name: BENCH_COPY.findings.tag('F1') })
    expect(mark.closest('.run-scrubber__mark')).toHaveStyle({ left: `${(8 / 12) * 100}%` })
    expect(await within(view).findByRole('region', { name: 'imu' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: BENCH_COPY.session.replay })).toHaveAttribute(
      'aria-pressed',
      'false'
    )
    expect(stateRow(8)).toContain(
      'File · <name>; This recording; Raw channels; the scrubber; part windows of mapped parts; recorded video and scans'
    )
  })
})

/** State 8's recording: `bench_sqlite.db3`'s shape (tests/fixtures/recordings/README.md): 12 s,
 *  eight topics, `/joint_states` cut into its joints, the arm and the IMU mapped to parts. */
const BAG_RUN = {
  ...RUN,
  id: uuid(201),
  session_id: null,
  name: 'bench_sqlite',
  origin: 'recorded',
  started_at: '2026-11-22T10:00:00Z',
  ended_at: '2026-11-22T10:00:12Z',
  subject: { kind: 'recording', root_id: null, part_ids: [ELBOW, IMU], source: 'recording' }
}
const BAG_MANIFEST = {
  ...MANIFEST,
  started_at: BAG_RUN.started_at,
  packets: [],
  devices: ['/imu/data', '/joint_states/arm'],
  parts: [
    { entity_id: IMU, name: 'imu', device_id: '/imu/data' },
    { entity_id: ELBOW, name: 'elbow', device_id: '/joint_states/arm' }
  ],
  // The arm passes 1.0 rad at 8 s (the publisher's sweep): one finding of the recording.
  findings: [
    {
      finding_id: uuid(301),
      rule_id: 'over_limit',
      subjects: [ELBOW],
      severity: 'warning',
      count: 1,
      first_seen: '2026-11-22T10:00:08Z',
      last_seen: '2026-11-22T10:00:12Z',
      headline: 'elbow goes past its limit',
      occurrences: [
        { from_at: '2026-11-22T10:00:08Z', to_at: '2026-11-22T10:00:12Z', derived: false }
      ]
    }
  ]
}
type BagKind = 'scalar' | 'camera' | 'lidar' | 'raw'
type BagWire = Record<string, unknown>
const bagChannel = (deviceId: string, type: string, kind: BagKind, count: number): BagWire => ({
  device_id: deviceId,
  topic: deviceId.startsWith('/joint_states/') ? '/joint_states' : deviceId,
  type,
  kind,
  count,
  rate_hz: count / 12,
  first_at: BAG_RUN.started_at,
  last_at: BAG_RUN.ended_at,
  signals: kind === 'scalar' ? ['value'] : [],
  reason: kind === 'raw' ? 'not_numeric' : null,
  part_id:
    ({ '/imu/data': IMU, '/joint_states/arm': ELBOW } as Record<string, string>)[deviceId] ?? null
})
const BAG_TOPICS = {
  file_name: 'bench_sqlite.db3',
  format: 'ros2_db3',
  duration_ms: 12_000,
  rebased: false,
  channels: [
    bagChannel('/battery/voltage', 'std_msgs/msg/Float64', 'scalar', 120),
    bagChannel('/camera/image/compressed', 'sensor_msgs/msg/CompressedImage', 'camera', 60),
    bagChannel('/camera/image_raw', 'sensor_msgs/msg/Image', 'camera', 60),
    bagChannel('/cmd_vel', 'geometry_msgs/msg/Twist', 'scalar', 120),
    bagChannel('/diagnostics', 'diagnostic_msgs/msg/DiagnosticArray', 'raw', 12),
    bagChannel('/imu/data', 'sensor_msgs/msg/Imu', 'scalar', 1200),
    bagChannel('/joint_states/arm', 'sensor_msgs/msg/JointState', 'scalar', 600),
    bagChannel('/joint_states/wheel_left_joint', 'sensor_msgs/msg/JointState', 'scalar', 600),
    bagChannel('/joint_states/wheel_right_joint', 'sensor_msgs/msg/JointState', 'scalar', 600),
    bagChannel('/scan', 'sensor_msgs/msg/LaserScan', 'lidar', 120)
  ],
  channels_cut: 0,
  names_refused: 0,
  messages_late: 0,
  stop: null,
  judged: 'done',
  unchecked: 0,
  robot_hint_name: null,
  robot_hint_overlap: 0,
  candidates: {}
}
const EMPTY_WINDOW = {
  from_ms: 0,
  to_ms: 12_000,
  bucket_ms: 10,
  source: 'recording',
  truncated: false,
  t0: null,
  series: []
}

/** The bench's reads, with the recording's run, its topics and its window reads. */
function bagAnswer(called: string, options: RequestOptions): unknown {
  const run = `/bench/runs/${BAG_RUN.id}`
  if (called.endsWith(`${run}/topics`)) return BAG_TOPICS
  if (called.includes(`${run}/window`)) return EMPTY_WINDOW
  if (called.endsWith(`${run}/findings`)) return { findings: [], insufficient: [] }
  if (called.endsWith(run)) return { summary: BAG_RUN, manifest: BAG_MANIFEST }
  return answer(called, options)
}

const TAG = { name: BENCH_COPY.findings.tag('F1') }
const actuators = (): HTMLElement =>
  screen.getByRole('region', { name: BENCH_COPY.window.titles.actuators(3) })

/** The arm with one finding on its elbow; the findings list, the picker and SOL's reply open. */
async function everyPlace(): Promise<{ list: HTMLElement; picker: HTMLElement; sol: HTMLElement }> {
  bench = {
    ...bench,
    parts: ARM_PARTS.slice(0, 3).map((view) => ofRobot(view, 'Rover arm')),
    sessions: [session([SHOULDER, ELBOW, WRIST])],
    findings: [FINDING]
  }
  useBenchLayoutStore.getState().addItems([{ id: ARM, kind: 'robot' }], 'menu')
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  render(
    <>
      <BenchScreen />
      <SolChat projectId={PROJECT} />
    </>
  )
  fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.findings.chip(1) }))
  fireEvent.click(screen.getByRole('button', { name: /^Rover arm/ }))
  fireEvent.change(screen.getByPlaceholderText('Ask about a signal, a change, a part…'), {
    target: { value: 'why?' }
  })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  const sol = await screen.findByTestId('citations-region')
  // SOLUSDEV-330: SOL's chips sit behind the "N sources" toggle until it is opened.
  fireEvent.click(within(sol).getByRole('button', { name: /^\d+ sources?$/ }))
  // Every read the screen started has answered before the test looks.
  await waitFor(() => expect(checksRead()).toBeGreaterThan(0))
  await act(async () => {})
  return {
    list: screen.getByRole('dialog', { name: BENCH_COPY.findings.listTitle }),
    picker: screen.getByRole('dialog', { name: /^Rover arm/ }),
    sol
  }
}

/** What a tag jump does: the list is closed, the window `scrolled` into view, its header focused
 *  and, in the Actuators window, the part's tile ringed. */
function expectJumpedToElbow(scrolled: unknown): void {
  expect(screen.queryByRole('dialog', { name: BENCH_COPY.findings.listTitle })).toBeNull()
  expect(scrolled).toBe(actuators())
  expect(actuators().querySelector('.bench-window__header')).toHaveFocus()
  expect(actuators().querySelector(`[data-bench-tile="${ELBOW}"]`)).toHaveClass(
    'bench-tile--ringed'
  )
}

describe('a finding’s tag, in every place', () => {
  const scrollIntoView = vi.fn()
  const jsdomScroll = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView')

  beforeEach(() => {
    Element.prototype.scrollIntoView = scrollIntoView
    vi.mocked(solApi.createSolConversation).mockResolvedValue({
      id: 'c1'
    } as solApi.SolConversation)
    vi.mocked(solApi.streamSolMessage).mockImplementation(async ({ onEvent }) => {
      const citations = [`[finding:${FINDING_ID}]`]
      onEvent({ type: 'message', role: 'assistant', content: 'One finding.', citations })
      onEvent({ type: 'done', conversationId: 'c1', turnId: 't1' })
    })
  })
  afterEach(() => {
    if (jsdomScroll) Object.defineProperty(Element.prototype, 'scrollIntoView', jsdomScroll)
    else Reflect.deleteProperty(Element.prototype, 'scrollIntoView')
  })

  it('shows the same tag in the list, the window header, the tile, the picker row and SOL’s chip', async () => {
    const { list, picker, sol } = await everyPlace()
    const header = actuators().querySelector<HTMLElement>('.bench-window__header') as HTMLElement
    const tile = actuators().querySelector<HTMLElement>(
      `[data-bench-tile="${ELBOW}"]`
    ) as HTMLElement
    const places = [list, header, tile, picker, sol].map((place) =>
      within(place).getByRole('button', TAG)
    )
    expect(places.map((tag) => tag.textContent)).toEqual(['F1', 'F1', 'F1', 'F1', 'F1'])
    expect(new Set(places).size).toBe(5)
    expect(screen.getAllByRole('button', TAG)).toHaveLength(5)
    // No other tile carries it.
    const other = actuators().querySelector<HTMLElement>(
      `[data-bench-tile="${WRIST}"]`
    ) as HTMLElement
    expect(within(other).queryByRole('button', TAG)).toBeNull()
  })

  it('marks all five when one is hovered, and none once the pointer leaves', async () => {
    const { sol } = await everyPlace()
    const hot = (): number => document.querySelectorAll('.finding-tag[data-hot]').length
    expect(hot()).toBe(0)
    fireEvent.mouseEnter(within(sol).getByRole('button', TAG))
    expect(hot()).toBe(5)
    fireEvent.mouseLeave(within(sol).getByRole('button', TAG))
    expect(hot()).toBe(0)
  })

  it('a click in the list closes the list, scrolls to the window and focuses its header', async () => {
    const { list } = await everyPlace()
    fireEvent.click(within(list).getByRole('button', TAG))
    expect(scrollIntoView).toHaveBeenCalledTimes(1)
    expectJumpedToElbow(scrollIntoView.mock.contexts[0])
    expect(useBenchFindingFocusStore.getState().focused).toBe(FINDING_ID) // P11-A 10: kept in view
  })

  it('a tag jump asked from SOL’s chip does the same jump, each time it is asked', async () => {
    await everyPlace()
    // What the sidebar does for a click on the tag inside SOL's finding chip (interface I11).
    const askJump = (): void =>
      act(() => useBenchFindingFocusStore.getState().requestJump(FINDING_ID))
    askJump()

    expect(scrollIntoView).toHaveBeenCalledTimes(1)
    expectJumpedToElbow(scrollIntoView.mock.contexts[0])
    askJump()
    expect(scrollIntoView).toHaveBeenCalledTimes(2)
  })

  it('a tag jump asked before the bench was drawn moves nothing when it opens', async () => {
    act(() => useBenchFindingFocusStore.getState().requestJump(FINDING_ID))
    await everyPlace()
    expect(scrollIntoView).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: BENCH_COPY.findings.listTitle })).toBeInTheDocument()
  })
})
