// SOLUSDEV-330 P2-21: the bench screen (docs/wireflows/live-bench.md). A column of three: the
// header, the window grid and the sessions bar. Things reach the bench by the add menu, the
// shell's "Show on Live Bench" and SOL; nothing is shown that was not read (no fabricated
// device, signal or state). The client is mocked at `api.request`, so every read and start the
// screen makes is the real one.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
import type { Finding } from '../../lib/api/findings'
import type { BenchSession } from '../../lib/api/resources'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import type { PartView, PartViewChannel } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore, type BenchItemInput } from './layout/benchLayoutStore'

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
const RUN_ID = uuid(200)
const FINDING_ID = uuid(300)
const BOARD = 'serial:ttyUSB0'
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`
const RUNS_PATH = `/projects/${PROJECT}/bench/runs`

const channel = (name: string, display: PartViewChannel['display'] = 'plot'): PartViewChannel => ({
  name,
  unit: null,
  display,
  range: null,
  role: null,
  declared: true,
  live: false
})
const partView = (id: string, name: string, channels: PartViewChannel[]): PartView => ({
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
  channels,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const IMU_VIEW = partView(IMU, 'imu', [
  channel('imu.roll'),
  channel('imu.pitch'),
  channel('imu.yaw')
])
const ELBOW_VIEW = partView(ELBOW, 'elbow', [channel('elbow.position', 'angle')])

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
    {
      device_id: 'usb/imu',
      timestamp: RUN.started_at,
      values: { roll: 1 },
      units: { roll: 'deg' }
    }
  ],
  sensors: [],
  parts: [{ entity_id: IMU, name: 'imu', device_id: 'usb/imu' }],
  snapshots: []
}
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

interface Wire {
  sessions: BenchSession[]
  parts: PartView[]
  runs: unknown[]
  findings: Finding[]
  /** `POST /bench/sessions`. */
  create: (body: unknown) => Promise<BenchSession>
  /** Every read and write fails. */
  down: boolean
}
let wire: Wire

type RequestOptions = { method?: string; body?: unknown } | undefined

function runsAnswer(path: string, post: boolean): unknown {
  const running = {
    ...RUN,
    status: 'running',
    ended_at: null,
    started_at: new Date().toISOString()
  }
  if (post) return path.endsWith('/stop') ? { ...running, status: 'completed' } : running
  if (path.endsWith('/findings')) return { findings: [], insufficient: [] }
  if (path.includes('/bench/runs?')) return { runs: wire.runs, next_cursor: null }
  return { summary: RUN, manifest: MANIFEST }
}

function answer(path: string, options: RequestOptions): unknown {
  const post = options?.method === 'POST'
  if (path.includes('/bench/part-views')) return { parts: wire.parts, complete: true }
  if (path === SESSIONS_PATH) return post ? wire.create(options?.body) : wire.sessions
  if (path.endsWith('/checks'))
    return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
  if (path.includes('/bench/runs')) return runsAnswer(path, post)
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

function routeApi(): void {
  requestMock.mockImplementation(async (path: string, options?: unknown) => {
    if (wire.down) throw new ApiError(503, 'unavailable', 'The service is not available.')
    return answer(path, options as RequestOptions) as never
  })
  pageMock.mockImplementation(async () => {
    if (wire.down) throw new ApiError(503, 'unavailable', 'The service is not available.')
    return { data: wire.findings, meta: { has_next: false, next_cursor: null } } as never
  })
}

function seedProject(): void {
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
}

/** What was on this person's bench already when the screen opens. */
function onBench(...items: BenchItemInput[]): void {
  useBenchLayoutStore.getState().addItems(items, 'menu')
}

const posts = (path: string): unknown[] =>
  requestMock.mock.calls
    .filter(
      ([called, options]) => called === path && (options as RequestOptions)?.method === 'POST'
    )
    .map(([, options]) => (options as RequestOptions)?.body)
const reads = (part: string): number =>
  requestMock.mock.calls.filter(
    ([called, options]) => called.includes(part) && (options as RequestOptions)?.method !== 'POST'
  ).length

const headerAdd = (): HTMLElement => {
  const button = document.querySelector<HTMLElement>('.bench-header__add')
  if (!button) throw new Error('the header has no + Add')
  return button
}
const wholeBenchButton = (): Promise<HTMLElement> =>
  screen.findByRole('button', { name: BENCH_COPY.empty.title })
const partWindow = (name: string): Promise<HTMLElement> => screen.findByRole('region', { name })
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

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  wire = {
    sessions: [],
    parts: [IMU_VIEW, ELBOW_VIEW],
    runs: [],
    findings: [],
    create: async () => {
      const started = session()
      wire.sessions = [started]
      return started
    },
    down: false
  }
  routeApi()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('BenchScreen: with nothing on the bench', () => {
  it('asks for a project when none is open, without touching the API', () => {
    const { container } = render(<BenchScreen />)
    const { title, body, status } = BENCH_COPY.noProject
    expect(screen.getByText(status)).toHaveTextContent('NO PROJECT OPEN')
    expect(screen.getByText(title)).toHaveTextContent('Live Bench watches connected hardware')
    // The whole body is the fixed copy: the bench follows no Workspace selection, and says so.
    expect(screen.getByText(body)).toBeInTheDocument()
    expect(container.textContent).not.toMatch(/narrow its signals|select a part in workspace/i)
    expect(requestMock).not.toHaveBeenCalled()
    expect(pageMock).not.toHaveBeenCalled()
  })

  it('is the header with + Add, one button filling the grid and the empty sessions bar', async () => {
    seedProject()
    const { container } = render(<BenchScreen />)
    const whole = await wholeBenchButton()
    await waitFor(() =>
      expect(requestMock).toHaveBeenCalledWith(SESSIONS_PATH, { signal: expect.any(AbortSignal) })
    )
    expect(await screen.findByText(BENCH_COPY.sessions.empty)).toBeInTheDocument()

    const column = container.querySelector('.bench-col')
    expect([...(column?.children ?? [])].map((child) => child.className)).toEqual([
      'bench-header',
      'bench-col__body',
      'bench-sessions-bar'
    ])
    const header = container.querySelector<HTMLElement>('.bench-header')
    expect(within(header as HTMLElement).getAllByRole('button')).toEqual([headerAdd()])
    expect(headerAdd()).toHaveTextContent(BENCH_COPY.add)
    const grid = container.querySelector<HTMLElement>('.bench-grid')
    expect(grid).toHaveClass('bench-grid--empty')
    expect([...(grid?.children ?? [])]).toEqual([whole])
    expect(whole).toHaveAttribute('data-span', '6')
    expect(screen.getByRole('navigation', { name: 'Sessions' })).toBeInTheDocument()

    // Nothing of the screen it replaces.
    for (const name of ['Manage connections', 'Add hardware', /pause/i, /add widget/i])
      expect(screen.queryByRole('button', { name })).toBeNull()
    for (const name of ['Runs and capture', 'Workspace widgets', /^Findings/, 'Live signals'])
      expect(screen.queryByRole('region', { name })).toBeNull()
    const text = container.textContent ?? ''
    for (const gone of [/camera/i, /lidar/i, /NOTHING STREAMING/, /Runs below/, /LIVE REASONING/])
      expect(text).not.toMatch(gone)
  })

  it('contains no fabricated devices, signals, or REAL/streaming labels', async () => {
    seedProject()
    const { container } = render(<BenchScreen />)
    await wholeBenchButton()
    const text = container.textContent ?? ''
    for (const made of [/STRIDER/i, /500 HZ/, /STREAMING/, /NO DEVICE CONNECTED/, /τ_/, /Live ·/])
      expect(text).not.toMatch(made)
    expect(container.querySelectorAll('.bench-window')).toHaveLength(0)
  })

  it('opens the add menu from the whole-bench button, and Onboard new hardware leaves', async () => {
    seedProject()
    const onAddHardware = vi.fn()
    render(<BenchScreen onAddHardware={onAddHardware} />)
    fireEvent.click(await wholeBenchButton())
    const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
    fireEvent.click(within(menu).getByRole('button', { name: BENCH_COPY.menu.onboard }))
    expect(onAddHardware).toHaveBeenCalledOnce()
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})

describe('BenchScreen: adding', () => {
  it('starts a connected part’s session and shows its window, Data check and one add tile', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    seedProject()
    const { container } = render(<BenchScreen />)
    await wholeBenchButton()
    await addFromMenu('imu')

    const imu = await partWindow('imu')
    expect(imu).toHaveAttribute('data-kind', 'imu')
    // An add closes the menu and gives the focus back to what opened it.
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(headerAdd()).toHaveFocus()
    expect(posts(SESSIONS_PATH)).toEqual([
      { mode: 'real', config: { provider: 'parts', part_ids: [IMU] } }
    ])
    // The session list is read every five seconds: the next read shows the new connection.
    await act(() => vi.advanceTimersByTimeAsync(5_000))
    expect(await partWindow(BENCH_COPY.window.titles.datacheck)).toBeInTheDocument()
    const tiles = container.querySelectorAll('.bench-add-tile')
    expect(tiles).toHaveLength(1)
    expect(tiles[0]).toHaveTextContent(BENCH_COPY.add)
    expect(tiles[0]).not.toHaveClass('bench-add-tile--empty')
    expect(container.querySelector('.bench-grid')?.lastElementChild?.previousElementSibling).toBe(
      tiles[0]
    )
  })
})

describe('BenchScreen: a start that is not let through', () => {
  it('asks once before a start that restarts a board, and retries with allow_restart', async () => {
    seedProject()
    wire.create = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError(409, 'restart_required', 'restart', [{ device_ref: BOARD }])
      )
      .mockResolvedValue(session())
    render(<BenchScreen />)
    await wholeBenchButton()
    await addFromMenu('imu')

    const confirm = await screen.findByRole('dialog', { name: BENCH_COPY.restart.title })
    expect(screen.getAllByRole('dialog')).toEqual([confirm])
    expect(confirm).toHaveTextContent(BENCH_COPY.restart.body([BOARD]))
    expect(posts(SESSIONS_PATH)).toHaveLength(1)
    fireEvent.click(within(confirm).getByRole('button', { name: BENCH_COPY.restart.confirm }))

    await waitFor(() => expect(posts(SESSIONS_PATH)).toHaveLength(2))
    expect(posts(SESSIONS_PATH)[1]).toEqual({
      mode: 'real',
      config: { provider: 'parts', part_ids: [IMU] },
      allow_restart: true
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(await partWindow('imu')).toBeInTheDocument()
  })

  it('adds nothing when the restart is not wanted', async () => {
    seedProject()
    wire.create = vi
      .fn()
      .mockRejectedValue(new ApiError(409, 'restart_required', 'restart', [{ device_ref: BOARD }]))
    render(<BenchScreen />)
    await wholeBenchButton()
    await addFromMenu('imu')
    const confirm = await screen.findByRole('dialog', { name: BENCH_COPY.restart.title })
    fireEvent.click(within(confirm).getByRole('button', { name: BENCH_COPY.restart.cancel }))

    expect(await wholeBenchButton()).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByRole('region', { name: 'imu' })).toBeNull()
    expect(posts(SESSIONS_PATH)).toHaveLength(1)
    expect(useBenchLayoutStore.getState().model.items).toEqual([])
  })

  it('shows a refused start in the header’s slot, and the grid keeps its place', async () => {
    seedProject()
    wire.create = vi
      .fn()
      .mockRejectedValue(
        new ApiError(503, 'source_unavailable', 'The local runner is not running.')
      )
    const { container } = render(<BenchScreen />)
    await wholeBenchButton()
    const column = container.querySelector('.bench-col') as HTMLElement
    const before = [...column.children]
    await addFromMenu('imu')

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('The local runner is not running.')
    expect(container.querySelector('.bench-header')).toContainElement(alert)
    expect([...column.children]).toEqual(before)
    expect(column.children[1]).toHaveClass('bench-col__body')
    expect(await wholeBenchButton()).toBeInTheDocument()
  })
})

describe('BenchScreen: what reaches the bench without the menu', () => {
  it('shows a session SOL started, without a click', async () => {
    seedProject()
    wire.sessions = [session({ started_via: 'sol' })]
    render(<BenchScreen />)
    expect(await partWindow('imu')).toBeInTheDocument()
    expect(useBenchLayoutStore.getState().model.items).toMatchObject([
      { id: IMU, kind: 'part', via: 'sol' }
    ])
    expect(posts(SESSIONS_PATH)).toEqual([])
  })

  it('never adopts a session started any other way', async () => {
    seedProject()
    wire.sessions = [session({ started_via: 'hardware' })]
    render(<BenchScreen />)
    await wholeBenchButton()
    await waitFor(() => expect(reads('/checks')).toBeGreaterThan(0))
    expect(screen.queryByRole('region', { name: 'imu' })).toBeNull()
    // A connection that carries nothing on the bench draws no window of its own either.
    expect(screen.queryByRole('region', { name: BENCH_COPY.window.titles.datacheck })).toBeNull()
  })

  it('adds a queued "Show on Live Bench" request without replacing what is there', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    useShellStore.getState().requestBenchAdd([{ id: ELBOW, kind: 'part' }])
    render(<BenchScreen />)
    expect(await partWindow('elbow')).toHaveAttribute('data-kind', 'actuator')
    expect(await partWindow('imu')).toBeInTheDocument()
    expect(useShellStore.getState().benchAdd).toEqual([])
    expect(useBenchLayoutStore.getState().model.items).toMatchObject([
      { id: IMU, via: 'menu' },
      { id: ELBOW, via: 'show' }
    ])
    await waitFor(() =>
      expect(posts(SESSIONS_PATH)).toEqual([
        { mode: 'real', config: { provider: 'parts', part_ids: [ELBOW] } }
      ])
    )
  })

  it('opens the add menu when the menu item asked for it', async () => {
    seedProject()
    useShellStore.getState().requestBenchAddMenu()
    render(<BenchScreen />)
    expect(await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })).toBeInTheDocument()
    expect(useShellStore.getState().benchAddMenu).toBe(false)
    expect(headerAdd()).toHaveAttribute('aria-expanded', 'true')
  })

  it('opens the findings list on the finding the shell handed over', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.findings = [FINDING]
    useShellStore.getState().requestBenchFinding(FINDING_ID)
    render(<BenchScreen />)
    // The list opens at once and says it is opening; the card is there once the findings are read.
    const list = await screen.findByRole('dialog', { name: BENCH_COPY.findings.listTitle })
    expect(await within(list).findByRole('button', { name: FINDING.headline })).toHaveAttribute(
      'aria-expanded',
      'true'
    )
    expect(within(list).queryByText(BENCH_COPY.findings.opening)).toBeNull()
    expect(requestMock).not.toHaveBeenCalledWith(`/projects/${PROJECT}/findings/${FINDING_ID}`)
    expect(useShellStore.getState().benchFinding).toBeNull()
    expect(pageMock).toHaveBeenCalledWith(
      `/projects/${PROJECT}/findings?status=open&robot=${IMU}&limit=500`
    )
  })
})

describe('BenchScreen: sessions and recording', () => {
  it('shows a recorded session’s evidence from its chip, with Back to live', async () => {
    seedProject()
    wire.runs = [RUN]
    render(<BenchScreen />)
    fireEvent.click(await screen.findByRole('button', { name: /pick and place/ }))

    // SOLUSDEV-330 P4: the chip opens the recorded session view, not the old run window.
    const view = await screen.findByRole('region', { name: 'pick and place' })
    expect(view).toHaveClass('recorded-session')
    const header = document.querySelector<HTMLElement>('.bench-header') as HTMLElement
    expect(header).toHaveTextContent(BENCH_COPY.status.run('pick and place'))
    expect(within(header).getAllByRole('button')).toEqual([
      within(header).getByRole('button', { name: BENCH_COPY.sessions.backToLive })
    ])

    fireEvent.click(within(header).getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    expect(await wholeBenchButton()).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'pick and place' })).toBeNull()
  })

  it('records the bench’s own connection, shows the timer, and a stop refreshes the bar', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    render(<BenchScreen />)
    const record = await screen.findByRole('button', { name: BENCH_COPY.record.idle })
    await waitFor(() => expect(record).not.toHaveAttribute('aria-disabled'))
    // A connection is open and nothing has arrived over a socket yet: both are said, as states.
    expect(screen.getByText(BENCH_COPY.status.waiting)).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.header.reconnecting)).toHaveAttribute('role', 'status')
    fireEvent.click(record)

    const timer = await screen.findByRole('timer')
    expect(timer).toHaveTextContent(/^REC \d\d:\d\d$/)
    expect(posts(RUNS_PATH)).toEqual([{ session_ids: [SESSION_ID], name: 'imu' }])
    await waitFor(() => expect(reads('/bench/runs?')).toBeGreaterThanOrEqual(2))
    const readsWhileRecording = reads('/bench/runs?')

    fireEvent.click(timer.closest('button') as HTMLElement)
    await waitFor(() => expect(posts(`${RUNS_PATH}/${RUN_ID}/stop`)).toHaveLength(1))
    await waitFor(() => expect(reads('/bench/runs?')).toBeGreaterThan(readsWhileRecording))
    expect(await screen.findByRole('button', { name: BENCH_COPY.record.idle })).toBeInTheDocument()
  })
})

describe('BenchScreen: taking off', () => {
  const STOP_SESSION = `${SESSIONS_PATH}/${SESSION_ID}/stop`
  const STOP_RUN = `${RUNS_PATH}/${RUN_ID}/stop`
  /** Open the picker (once) and press `Take off the bench` on its one row. */
  async function takeOffFromPicker(): Promise<void> {
    if (!screen.queryByRole('button', { name: BENCH_COPY.picker.takeOff }))
      fireEvent.click(await screen.findByRole('button', { name: 'imu' }))
    fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.picker.takeOff }))
  }

  it('takes a part off and stops the connection that is left with nothing on the bench', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    render(<BenchScreen />)
    await partWindow('imu')
    await takeOffFromPicker()

    expect(await wholeBenchButton()).toBeInTheDocument()
    await waitFor(() => expect(posts(STOP_SESSION)).toHaveLength(1))
    expect(useBenchLayoutStore.getState().model.items).toEqual([])
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('asks before a recorded connection is taken off, and stops the recording first', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session({ recording: { run_id: RUN_ID, started_at: RUN.started_at } })]
    render(<BenchScreen />)
    await partWindow('imu')
    await takeOffFromPicker()

    const { body, last, cancel, confirm } = BENCH_COPY.takeOff
    const ask = await screen.findByText(body('imu'))
    expect(screen.getByText(last)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: cancel }))
    expect(ask).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'imu' })).toBeInTheDocument()
    expect(posts(STOP_RUN)).toEqual([])
    expect(posts(STOP_SESSION)).toEqual([])

    await takeOffFromPicker()
    fireEvent.click(await screen.findByRole('button', { name: confirm }))
    await waitFor(() => expect(posts(STOP_SESSION)).toHaveLength(1))
    const order = requestMock.mock.calls.map(([called]) => called)
    expect(order.indexOf(STOP_RUN)).toBeGreaterThan(-1)
    expect(order.indexOf(STOP_RUN)).toBeLessThan(order.indexOf(STOP_SESSION))
    expect(await wholeBenchButton()).toBeInTheDocument()
  })
})

describe('BenchScreen: this person’s bench', () => {
  it('says in the header’s slot when the bench could not be saved, or is full', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    useBenchLayoutStore.setState({ saveFailed: true })
    const { container } = render(<BenchScreen />)
    const saved = await screen.findByText(BENCH_COPY.header.saveFailed)
    expect(saved).toHaveAttribute('role', 'status')
    expect(container.querySelector('.bench-header')).toContainElement(saved)

    act(() => useBenchLayoutStore.setState({ full: true }))
    expect(screen.getByText(BENCH_COPY.header.full)).toHaveAttribute('role', 'status')
    expect(screen.queryByText(BENCH_COPY.header.saveFailed)).toBeNull()
    expect(await partWindow('imu')).toBeInTheDocument()
    await settled()
  })

  it('starts the finding tags afresh when another project opens, not when this one reopens', async () => {
    seedProject()
    const first = render(<BenchScreen />)
    await wholeBenchButton()
    act(() => useBenchFindingFocusStore.getState().setFindings([{ id: FINDING_ID, at: 1 }]))
    first.unmount()
    render(<BenchScreen />)
    await wholeBenchButton()
    expect(useBenchFindingFocusStore.getState().tags.size).toBe(1)

    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } }))
    await waitFor(() => expect(useBenchFindingFocusStore.getState().tags.size).toBe(0))
    expect(useBenchLayoutStore.getState().scope).toBe(JSON.stringify([null, 'p2']))
    expect(await wholeBenchButton()).toBeInTheDocument()
  })
})

describe('BenchScreen: when the server does not answer', () => {
  it('renders its failed states and leaves no promise unhandled', async () => {
    const unhandled = vi.fn()
    process.on('unhandledRejection', unhandled)
    try {
      seedProject()
      onBench({ id: IMU, kind: 'part' })
      wire.down = true
      const { container } = render(<BenchScreen />)

      const alert = await screen.findByText(BENCH_COPY.header.loadFailed)
      expect(alert).toHaveAttribute('role', 'alert')
      expect(container.querySelector('.bench-header')).toContainElement(alert)
      expect(await screen.findByText(BENCH_COPY.sessions.loadFailed)).toBeInTheDocument()
      // Nothing is claimed about a part that could not be read.
      expect(container.querySelectorAll('.bench-window')).toHaveLength(0)
      expect(container.textContent).not.toMatch(/Live ·|No longer available/)

      wire.down = false
      const header = container.querySelector<HTMLElement>('.bench-header') as HTMLElement
      fireEvent.click(within(header).getByRole('button', { name: BENCH_COPY.header.retry }))
      expect(await partWindow('imu')).toBeInTheDocument()
      expect(screen.queryByText(BENCH_COPY.header.loadFailed)).toBeNull()
      await settled()
      expect(unhandled).not.toHaveBeenCalled()
    } finally {
      process.off('unhandledRejection', unhandled)
    }
  })
})
