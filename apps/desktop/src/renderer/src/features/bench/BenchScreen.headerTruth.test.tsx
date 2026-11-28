// SOLUSDEV-330 P2 fixes (DA2): what the bench screen hands to its header, its grid and its one
// realtime source (docs/wireflows/live-bench.md §3, §4, §6, §10, §15, Appendix B). A finding SOL
// cited opens whatever is on the bench; a refusal does not outlive the next act; a failed
// findings read is said; a part whose data stopped reads `Not connected`; Raw channels lists the
// bench's own connections only; the scene's devices are read by the one source. The client is
// mocked at `api.request`, so every read and start the screen makes is the real one.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
import type { Finding } from '../../lib/api/findings'
import type { BenchDeviceRecent, BenchSession } from '../../lib/api/resources'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { workspaceSessionGeneration } from '../graph/workspaceSession'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import type { PartView } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore, type BenchItemInput } from './layout/benchLayoutStore'
import { publishSceneDeviceIds } from './scene/sceneDeviceIds'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
// SOL's own transport: the bench tells SOL through it, and no test may reach the network.
vi.mock('../sol/solApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../sol/solApi')>()),
  listSolConfirmations: vi.fn(async () => []),
  listSolTurns: vi.fn(async () => []),
  createSolConversation: vi.fn(async () => {
    throw new Error('offline')
  }),
  streamSolMessage: vi.fn(async () => undefined)
}))

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const IMU = uuid(11)
const ELBOW = uuid(12)
const SESSION_ID = uuid(100)
const OTHER_SESSION = uuid(101)
const FINDING_ID = uuid(300)
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`
const RUNS_PATH = `/projects/${PROJECT}/bench/runs`
const FINDING_PATH = `/projects/${PROJECT}/findings/${FINDING_ID}`
const COPY = BENCH_COPY.header
const DOWN = new ApiError(503, 'unavailable', 'The service is not available.')
const RUNNER_DOWN = 'The local runner is not running.'

const partView = (id: string, name: string, signal: string): PartView =>
  ({
    entity_id: id,
    name,
    model: null,
    root_id: id,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: false,
    plain: false,
    device_keys: [`usb/${name}`],
    channels: [
      {
        name: signal,
        unit: null,
        display: 'plot',
        range: null,
        role: null,
        declared: true,
        live: false
      }
    ],
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: null },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  }) as PartView
const IMU_VIEW = partView(IMU, 'imu', 'imu.roll')
const ELBOW_VIEW = partView(ELBOW, 'elbow', 'elbow.load')

const session = (extra: Partial<BenchSession> = {}): BenchSession => ({
  id: SESSION_ID,
  mode: 'real',
  provider: 'parts',
  status: 'active',
  link: 'streaming',
  label: 'imu',
  created_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: ['usb/imu'],
  counts: { ingested: 1, unresolved: 0 },
  last_summary: null,
  subject: { kind: 'part', root_id: IMU, name: 'imu', part_ids: [] },
  part_ids: [IMU],
  links: [],
  mine: true,
  started_via: 'bench',
  recording: null,
  ...extra
})

const FINDING: Finding = {
  id: FINDING_ID,
  rule_id: 'rate_drift',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'imu is slower than its config says',
  explanation: '',
  detail: null,
  robot_id: IMU,
  subjects: [IMU],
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
/** The IMU's check with a rate reference: what lets Data check read `Rate steady`. */
const RATE_CHECK = {
  part_id: IMU,
  root_id: IMU,
  channels: [],
  references: [{ channel: null, quantity: null, slot: 'rate', source: 'config', judged: false }],
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
}
/** A recorded session of the sessions bar, and what its chip opens. */
const RUN = {
  id: uuid(200),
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
const RUN_EVIDENCE = {
  summary: RUN,
  manifest: {
    schema_version: 1,
    robot_id: null,
    started_at: RUN.started_at,
    packets: [],
    sensors: [],
    parts: [],
    snapshots: []
  }
}
const RUN_FINDINGS = { findings: [], insufficient: [] }
const raw = (deviceId: string, signal: string): BenchDeviceRecent => ({
  device_id: deviceId,
  resolved_entity_id: null,
  signals: [{ signal, points: [{ timestamp: new Date().toISOString(), value: 512 }] }]
})

interface Wire {
  sessions: BenchSession[]
  parts: PartView[]
  findings: Finding[]
  /** What `GET /findings/{id}` answers with; null is a read that fails. */
  cited: Finding | null
  /** What `GET /bench/device-recent` holds, by device. */
  devices: BenchDeviceRecent[]
  /** The parts of every session's checks read. */
  checks: unknown[]
  /** The recorded sessions of the sessions bar. */
  runs: unknown[]
  /** `POST /bench/sessions`. */
  create: () => Promise<BenchSession>
  /** `POST /bench/runs`. */
  record: () => Promise<unknown>
  partsDown: boolean
  findingsDown: boolean
}
let wire: Wire

type RequestOptions = { method?: string } | undefined

function recentAnswer(path: string): unknown {
  const asked = new URLSearchParams(path.split('?')[1]).getAll('device_id')
  return { devices: wire.devices.filter((device) => asked.includes(device.device_id)) }
}

function checksAnswer(path: string): unknown {
  const assessed = wire.checks.length > 0 ? '2026-11-18T10:00:05Z' : null
  const sessionId = path.split('/').at(-2)
  return { session_id: sessionId, parts: wire.checks, assessed_at: assessed, truncated: false }
}

function partsAnswer(): unknown {
  if (wire.partsDown) throw DOWN
  return { parts: wire.parts, complete: true }
}

function citedAnswer(): unknown {
  if (wire.cited === null) throw new ApiError(404, 'not_found', 'Not found.')
  return wire.cited
}

type Route = readonly [
  matches: (path: string, post: boolean) => boolean,
  answer: (path: string) => unknown
]
/** The first route that matches answers; a read no route names answers `[]`. */
const ROUTES: readonly Route[] = [
  [(path) => path.includes('/bench/part-views'), partsAnswer],
  [(path) => path.includes(`/projects/${PROJECT}/findings/`), citedAnswer],
  [(path, post) => path === SESSIONS_PATH && post, () => wire.create()],
  [(path) => path === SESSIONS_PATH, () => wire.sessions],
  [(path, post) => path === RUNS_PATH && post, () => wire.record()],
  [(path) => path.endsWith('/checks'), checksAnswer],
  [(path) => path.includes('/bench/runs?'), () => ({ runs: wire.runs, next_cursor: null })],
  [(path) => path.endsWith(`/bench/runs/${RUN.id}/findings`), () => RUN_FINDINGS],
  [(path) => path.endsWith(`/bench/runs/${RUN.id}`), () => RUN_EVIDENCE],
  [(path) => path.includes('/bench/telemetry-devices'), () => ({ device_ids: [] })],
  [(path) => path.includes('/bench/device-recent'), recentAnswer]
]

function answer(path: string, options: RequestOptions): unknown {
  const post = options?.method === 'POST'
  const route = ROUTES.find(([matches]) => matches(path, post))
  return route ? route[1](path) : []
}

function seedProject(): void {
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
}
/** What was on this person's bench already when the screen opens. */
function onBench(...items: BenchItemInput[]): void {
  useBenchLayoutStore.getState().addItems(items, 'menu')
}
/** A sample of the IMU that arrived `agoMs` ago, as the one realtime source would hand it over. */
function imuSample(agoMs: number): void {
  const auth = useAuthStore.getState()
  const scope = [PROJECT, `${auth.status}:${auth.user?.email ?? ''}`, workspaceSessionGeneration()]
  const at = Date.now() - agoMs
  const points = [{ timestamp: new Date(at).toISOString(), value: 1 }]
  const device = {
    device_id: 'usb/imu',
    resolved_entity_id: null,
    signals: [{ ...SERIES, points }]
  }
  act(() => benchSampleRing.ingest(JSON.stringify(scope), [device], at))
}
const SERIES = { signal: 'imu.roll' }

const header = (): HTMLElement =>
  document.querySelector<HTMLElement>('.bench-header') as HTMLElement
const headerAdd = (): HTMLElement =>
  document.querySelector<HTMLElement>('.bench-header__add') as HTMLElement
const statusChip = (): string =>
  document.querySelector('.bench-status-chip')?.textContent ?? 'no status chip'
const partWindow = (name: string): Promise<HTMLElement> => screen.findByRole('region', { name })
const findingsList = (): Promise<HTMLElement> =>
  screen.findByRole('dialog', { name: BENCH_COPY.findings.listTitle })
const reads = (part: string): number =>
  requestMock.mock.calls.filter(([called]) => called.includes(part)).length
/** Every read the screen has started gets to answer. */
const settled = (): Promise<void> =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })

/** Open the add menu and press `Add` on the row of the part named `name`. */
async function addFromMenu(name: string): Promise<void> {
  fireEvent.click(headerAdd())
  const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
  fireEvent.click(await within(menu).findByRole('button', { name: 'Add', description: name }))
}
/** A start the server refuses: the slot then reads the server's sentence. */
function refuseStarts(): void {
  wire.create = () => Promise.reject(new ApiError(503, 'source_unavailable', RUNNER_DOWN))
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  publishSceneDeviceIds([])
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  wire = {
    sessions: [],
    parts: [IMU_VIEW, ELBOW_VIEW],
    findings: [],
    cited: FINDING,
    devices: [],
    checks: [],
    create: async () => session(),
    runs: [],
    record: async () => ({}),
    partsDown: false,
    findingsDown: false
  }
  requestMock.mockImplementation(
    async (path: string, options?: unknown) => answer(path, options as RequestOptions) as never
  )
  pageMock.mockImplementation(async () => {
    if (wire.findingsDown) throw DOWN
    return { data: wire.findings, meta: { has_next: false, next_cursor: null } } as never
  })
})

afterEach(() => {
  vi.useRealTimers()
  publishSceneDeviceIds([])
})

describe('BenchScreen: a finding SOL cited', () => {
  it('opens on an empty bench, read by id, with + Add still the only header button', async () => {
    seedProject()
    useShellStore.getState().requestBenchFinding(FINDING_ID)
    render(<BenchScreen />)

    const list = await findingsList()
    const card = await within(list).findByRole('button', { name: FINDING.headline })
    expect(card).toHaveAttribute('aria-expanded', 'true')
    expect(requestMock).toHaveBeenCalledWith(FINDING_PATH)
    expect(useShellStore.getState().benchFinding).toBeNull()
    expect(header().querySelectorAll(':scope > div > button')).toHaveLength(1)
    expect(header().querySelector('.bench-findings-chip__button')).toBeNull()
    await settled()
  })

  it('opens when its part is not on the bench, above the bench’s own findings', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.findings = [FINDING]
    const elsewhere = uuid(301)
    wire.cited = { ...FINDING, id: elsewhere, headline: 'elbow runs hot', subjects: [ELBOW] }
    useShellStore.getState().requestBenchFinding(elsewhere)
    render(<BenchScreen />)

    const list = await findingsList()
    const cards = (): HTMLElement[] =>
      within(list).queryAllByRole('button', { name: /elbow runs hot|imu is slower/ })
    // The bench's own list is read first, then the cited finding it does not hold, by id.
    await waitFor(() =>
      expect(cards().map((card) => card.getAttribute('aria-expanded'))).toEqual(['true', 'false'])
    )
    expect(cards()[0]).toHaveTextContent('elbow runs hot')
    expect(reads(`/findings/${elsewhere}`)).toBe(1)
  })

  it('says so, and draws no card, when the cited finding cannot be read', async () => {
    seedProject()
    wire.cited = null
    useShellStore.getState().requestBenchFinding(FINDING_ID)
    render(<BenchScreen />)

    const list = await findingsList()
    expect(await within(list).findByRole('alert')).toHaveTextContent(BENCH_COPY.findings.notFound)
    expect(within(list).queryByRole('button')).toBeNull()
  })
})

describe('BenchScreen: a finding SOL cited that the bench holds', () => {
  it('does not read by id a finding the bench’s own list is still loading', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.findings = [FINDING]
    useShellStore.getState().requestBenchFinding(FINDING_ID)
    render(<BenchScreen />)

    const list = await findingsList()
    expect(await within(list).findByRole('button', { name: FINDING.headline })).toHaveAttribute(
      'aria-expanded',
      'true'
    )
    await settled()
    expect(reads(FINDING_PATH)).toBe(0)
  })

  it('opens the list again when the same finding is cited a second time', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.findings = [FINDING]
    useShellStore.getState().requestBenchFinding(FINDING_ID)
    render(<BenchScreen />)
    await within(await findingsList()).findByRole('button', { name: FINDING.headline })

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: BENCH_COPY.findings.listTitle })).toBeNull()
    act(() => useShellStore.getState().requestBenchFinding(FINDING_ID))

    const again = await findingsList()
    expect(within(again).getByRole('button', { name: FINDING.headline })).toHaveAttribute(
      'aria-expanded',
      'true'
    )
    await settled()
  })
})

describe('BenchScreen: a refusal in the header’s slot', () => {
  it('leaves at the person’s next act on the bench', async () => {
    seedProject()
    refuseStarts()
    render(<BenchScreen />)
    await screen.findByRole('button', { name: BENCH_COPY.empty.title })
    await addFromMenu('imu')
    expect(await screen.findByRole('alert')).toHaveTextContent(RUNNER_DOWN)

    fireEvent.click(headerAdd())
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByText(RUNNER_DOWN)).toBeNull()
  })

  it('gives its place to the refusal of the next act', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    refuseStarts()
    wire.record = () =>
      Promise.reject(new ApiError(409, 'nothing_to_record', 'There is nothing to record yet.'))
    render(<BenchScreen />)
    await partWindow('imu')
    await addFromMenu('elbow')
    expect(await screen.findByRole('alert')).toHaveTextContent(RUNNER_DOWN)

    const record = screen.getByRole('button', { name: BENCH_COPY.record.idle })
    await waitFor(() => expect(record).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(record)
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('There is nothing to record yet.')
    )
    expect(screen.queryByText(RUNNER_DOWN)).toBeNull()
  })

  it('gives its place to a part read that fails after it, with its Retry', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    refuseStarts()
    render(<BenchScreen />)
    await partWindow('imu')
    await addFromMenu('elbow')
    expect(await screen.findByRole('alert')).toHaveTextContent(RUNNER_DOWN)

    // The next read of the session list shows one more session: the part views are read again.
    wire.partsDown = true
    wire.sessions = [session(), session({ id: OTHER_SESSION, part_ids: [], device_ids: [] })]
    await act(() => vi.advanceTimersByTimeAsync(5_000))

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(COPY.loadFailed))
    expect(within(header()).getByRole('button', { name: COPY.retry })).toBeInTheDocument()
    expect(screen.queryByText(RUNNER_DOWN)).toBeNull()
  })
})

describe('BenchScreen: findings that could not be read', () => {
  it('are said in the header with Retry, and no window says all is well meanwhile', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    wire.checks = [RATE_CHECK]
    wire.findingsDown = true
    render(<BenchScreen />)

    const said = await within(header()).findByText(BENCH_COPY.findings.unavailable)
    expect(said).toHaveAttribute('role', 'alert')
    const check = await partWindow(BENCH_COPY.window.titles.datacheck)
    expect(await within(check).findByText(BENCH_COPY.datacheck.rateNotChecked)).toBeInTheDocument()
    expect(within(check).queryByText(BENCH_COPY.datacheck.rateSteady)).toBeNull()

    wire.findingsDown = false
    const before = pageMock.mock.calls.length
    fireEvent.click(within(header()).getByRole('button', { name: COPY.retry }))
    await waitFor(() => expect(pageMock.mock.calls.length).toBeGreaterThan(before))
    await waitFor(() => expect(screen.queryByText(BENCH_COPY.findings.unavailable)).toBeNull())
    expect(await within(check).findByText(BENCH_COPY.datacheck.rateSteady)).toBeInTheDocument()
  })
})

describe('BenchScreen: a part whose data stopped', () => {
  it('reads Not connected in the picker and the status chip, and Connected again with data', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    render(<BenchScreen />)
    await partWindow('imu')
    // A connection that never sent data is not one whose data stopped.
    await waitFor(() => expect(statusChip()).toBe(BENCH_COPY.status.waiting))
    fireEvent.click(screen.getByRole('button', { name: 'imu' }))
    const rows = await screen.findByRole('dialog', { name: 'imu' })
    const ring = (): string | undefined =>
      rows.querySelector<HTMLElement>('.bench-picker__ring')?.dataset.status
    expect(ring()).toBe('connected')

    imuSample(5_000)
    await waitFor(() => expect(statusChip()).toBe(BENCH_COPY.status.off))
    expect(ring()).toBe('not_connected')
    expect(rows.querySelector('.bench-picker__word')).toHaveTextContent('Not connected')
    // The picker and the greyed window read the same ring.
    await waitFor(async () =>
      expect(await partWindow('imu')).toHaveTextContent(/last data \d+ s ago/)
    )

    imuSample(0)
    await waitFor(() => expect(statusChip()).toBe(BENCH_COPY.status.live(1)))
    expect(ring()).toBe('connected')
  })

  it('reads data of an earlier session as no data yet on a connection opened since (D3.1)', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    const opened = new Date(Date.now() - 2 * 60_000).toISOString()
    const counts = { ingested: 0, unresolved: 0 }
    wire.sessions = [session({ created_at: opened, link: 'connected', counts })]
    render(<BenchScreen />)
    await partWindow('imu')
    imuSample(12 * 60_000)
    await settled()
    await waitFor(() => expect(statusChip()).toBe(BENCH_COPY.status.waiting))
    fireEvent.click(screen.getByRole('button', { name: 'imu' }))
    const rows = await screen.findByRole('dialog', { name: 'imu' })
    const ring = (): string | undefined =>
      rows.querySelector<HTMLElement>('.bench-picker__ring')?.dataset.status
    expect(ring()).toBe('connected')

    // Data that arrived on this connection and then stopped still reads Not connected.
    imuSample(5_000)
    await waitFor(() => expect(statusChip()).toBe(BENCH_COPY.status.off))
    expect(ring()).toBe('not_connected')
  })
})

describe('BenchScreen: what the grid and the one realtime source are given', () => {
  it('lists in Raw channels only the devices of the sessions the bench carries', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    // Another connection of the same person, started from the Hardware page: not on the bench.
    const elsewhere = session({
      id: OTHER_SESSION,
      label: 'elbow',
      device_ids: ['b-raw'],
      subject: { kind: 'part', root_id: ELBOW, name: 'elbow', part_ids: [] },
      part_ids: [ELBOW],
      started_via: 'hardware'
    })
    wire.sessions = [session({ device_ids: ['usb/imu', 'a-raw'] }), elsewhere]
    wire.devices = [raw('a-raw', 'adc0'), raw('b-raw', 'adc9')]
    render(<BenchScreen />)

    const window = await partWindow(BENCH_COPY.window.titles.raw(1))
    expect(window).toHaveTextContent('a-raw')
    expect(window).not.toHaveTextContent('b-raw')
    await waitFor(() => expect(reads('device_id=b-raw')).toBeGreaterThan(0))
    await settled()
    expect(screen.queryByRole('region', { name: BENCH_COPY.window.titles.raw(2) })).toBeNull()
  })

  it('draws no Raw channels window for a device of a connection the bench does not carry', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    const elsewhere = session({
      id: OTHER_SESSION,
      device_ids: ['b-raw'],
      subject: { kind: 'part', root_id: ELBOW, name: 'elbow', part_ids: [] },
      part_ids: [ELBOW],
      started_via: 'hardware'
    })
    wire.sessions = [session(), elsewhere]
    wire.devices = [raw('b-raw', 'adc9')]
    render(<BenchScreen />)
    await partWindow('imu')
    await waitFor(() => expect(reads('device_id=b-raw')).toBeGreaterThan(0))
    await settled()

    expect(screen.queryByRole('region', { name: /^Raw channels/ })).toBeNull()
    expect(useBenchLayoutStore.getState().model.derived?.raw).toBeUndefined()
  })

  it('reads the devices the scene window is bound to through the one realtime source', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    publishSceneDeviceIds(['scene/j1'])
    render(<BenchScreen />)
    await partWindow('imu')

    await waitFor(() => expect(reads('device_id=scene%2Fj1')).toBeGreaterThan(0))
  })

  it('reads a device the scene and a session both name with the session only', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session({ device_ids: ['usb/imu', 'scene/j1'] })]
    publishSceneDeviceIds(['scene/j1'])
    render(<BenchScreen />)
    await partWindow('imu')

    const withSession = 'device_id=scene%2Fj1&device_id=usb%2Fimu'
    await waitFor(() => expect(reads(withSession)).toBeGreaterThan(0))
    await settled()
    // Before the session list is read, scene/j1 is an extra device and is read alone. Once a
    // session names it, it is read with that session's group only: never alone in the same cycle.
    const named = requestMock.mock.calls
      .map(([path]) => path)
      .filter((path) => path.includes('scene%2Fj1'))
    const after = named.slice(named.findIndex((path) => path.includes(withSession)))
    expect(after.length).toBeGreaterThan(0)
    expect(after.every((path) => path.includes(withSession))).toBe(true)
  })
})

describe('BenchScreen: Data check speaks of the bench’s own sessions', () => {
  /** The bench carries the IMU's session; another live session carries nothing on the bench. */
  const elsewhere = (): BenchSession =>
    session({
      id: OTHER_SESSION,
      device_ids: [],
      subject: { kind: 'part', root_id: ELBOW, name: 'elbow', part_ids: [] },
      part_ids: [ELBOW],
      started_via: 'hardware'
    })
  const failChecksOf = (failing: string): void => {
    requestMock.mockImplementation(async (path: string, options?: unknown) => {
      if (path.endsWith(`/sessions/${failing}/checks`)) throw DOWN
      return answer(path, options as RequestOptions) as never
    })
  }

  it('says nothing has arrived when only a session the bench does not carry failed its read', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session(), elsewhere()]
    failChecksOf(OTHER_SESSION)
    render(<BenchScreen />)

    const check = await partWindow(BENCH_COPY.window.titles.datacheck)
    await waitFor(() => expect(reads(`/sessions/${OTHER_SESSION}/checks`)).toBeGreaterThan(0))
    await settled()
    expect(within(check).getByText(BENCH_COPY.datacheck.nothingYet)).toBeInTheDocument()
    expect(within(check).queryByText(BENCH_COPY.datacheck.readFailed)).toBeNull()
  })

  it('says the checks could not be read when the bench’s own session failed its read', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session(), elsewhere()]
    failChecksOf(SESSION_ID)
    render(<BenchScreen />)

    const check = await partWindow(BENCH_COPY.window.titles.datacheck)
    expect(await within(check).findByText(BENCH_COPY.datacheck.readFailed)).toBeInTheDocument()
  })
})

describe('BenchScreen: the grid of a bench that is not empty', () => {
  it('keeps the small add tile, and the item in the picker, when no item reaches a visible part', async () => {
    seedProject()
    // A part its onboarder has hidden since: it is on the stored bench and in no part view.
    onBench({ id: uuid(99), kind: 'part' })
    const { container } = render(<BenchScreen />)

    const tile = await waitFor(() => {
      const found = container.querySelector<HTMLElement>('.bench-add-tile')
      expect(found).not.toBeNull()
      return found as HTMLElement
    })
    expect(tile).not.toHaveClass('bench-add-tile--empty')
    expect(tile).toHaveTextContent(BENCH_COPY.add)
    expect(container.querySelector('.bench-grid')).not.toHaveClass('bench-grid--empty')
    expect(screen.queryByRole('button', { name: BENCH_COPY.empty.title })).toBeNull()
    expect(header().querySelector('.bench-picker__label')).toHaveTextContent(BENCH_COPY.picker.gone)
    await settled()
  })

  it('lets a window enter once: not again when the grid comes back from a recorded session', async () => {
    const T = Date.UTC(2026, 10, 19, 10, 0, 0)
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(T)
    seedProject()
    wire.runs = [RUN]
    wire.create = async () => {
      wire.sessions = [session()]
      return session()
    }
    render(<BenchScreen />)
    await screen.findByRole('button', { name: BENCH_COPY.empty.title })
    vi.setSystemTime(T + 1_000)
    await addFromMenu('imu')
    expect(await partWindow('imu')).toHaveClass('bench-window--enter')

    vi.setSystemTime(T + 5_000)
    fireEvent.click(await screen.findByRole('button', { name: /pick and place/ }))
    await partWindow('pick and place')
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    expect(await partWindow('imu')).not.toHaveClass('bench-window--enter')
    await settled()
  })
})
