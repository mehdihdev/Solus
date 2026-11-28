// SOLUSDEV-330 P2 fixes (DA1): the bench screen says what is true about sessions and recordings
// (docs/wireflows/live-bench.md §3, §7 to §9, §11, Appendix D). The session list is read every
// five seconds only; what the screen itself started and stopped is known at once. The sessions
// bar follows a recording whoever started or stopped it. The client is mocked at `api.request`.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import type { Finding } from '../../lib/api/findings'
import type { BenchSession } from '../../lib/api/resources'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import type { SolChat } from '../sol/useSolChat'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import type { PartView } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore, type BenchItemInput } from './layout/benchLayoutStore'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
// SOL's chat is a stub: the tests say when a turn streams, and see what the bench tells SOL.
const chat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({ useSolChat: (): SolChat => chat as unknown as SolChat }))

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const IMU = uuid(11)
const SESSION_ID = uuid(100)
const RUN_ID = uuid(200)
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`
const RUNS_PATH = `/projects/${PROJECT}/bench/runs`
const POLL_MS = 5_000

const IMU_VIEW = {
  entity_id: IMU,
  name: 'imu',
  model: null,
  root_id: IMU,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: false,
  plain: false,
  device_keys: ['usb/imu'],
  channels: [
    {
      name: 'imu.roll',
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
} as unknown as PartView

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

const run = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
  id: RUN_ID,
  robot_id: null,
  session_id: SESSION_ID,
  name: 'pick and place',
  origin: 'live',
  status: 'completed',
  started_at: new Date(Date.now() - 180_000).toISOString(),
  ended_at: new Date().toISOString(),
  packet_count: 1,
  drop_count: 0,
  artifact_id: null,
  ...extra
})
const RUNNING = { status: 'running', ended_at: null }
const recording = { run_id: RUN_ID, started_at: new Date().toISOString() }

interface Wire {
  sessions: BenchSession[]
  runs: unknown[]
  findings: Finding[]
  /** `POST /bench/sessions`. */
  create: () => Promise<BenchSession>
}
let wire: Wire

type RequestOptions = { method?: string; body?: unknown } | undefined

const MANIFEST = {
  schema_version: 1,
  robot_id: null,
  started_at: '2026-11-17T10:00:00Z',
  packets: [],
  sensors: [],
  parts: [],
  snapshots: []
}

function sessionsAnswer(path: string, post: boolean): unknown {
  if (path === SESSIONS_PATH) return post ? wire.create() : wire.sessions
  if (post) return session({ status: 'ended' })
  return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
}

function runsAnswer(path: string): unknown {
  if (path.includes('/bench/runs?')) return { runs: wire.runs, next_cursor: null }
  if (path.endsWith('/findings')) return { findings: [], insufficient: [] }
  return { summary: run(), manifest: MANIFEST }
}

function answer(path: string, options: RequestOptions): unknown {
  if (path.includes('/bench/part-views')) return { parts: [IMU_VIEW], complete: true }
  if (path.startsWith(SESSIONS_PATH)) return sessionsAnswer(path, options?.method === 'POST')
  if (path.includes('/bench/runs')) return runsAnswer(path)
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const posts = (path: string): unknown[] =>
  requestMock.mock.calls
    .filter(
      ([called, options]) => called === path && (options as RequestOptions)?.method === 'POST'
    )
    .map(([, options]) => (options as RequestOptions)?.body)
const runReads = (): number =>
  requestMock.mock.calls.filter(([called]) => called.includes('/bench/runs?')).length

function seedProject(): void {
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
}
function onBench(...items: BenchItemInput[]): void {
  useBenchLayoutStore.getState().addItems(items, 'menu')
}
const headerAdd = (): HTMLElement => {
  const button = document.querySelector<HTMLElement>('.bench-header__add')
  if (!button) throw new Error('the header has no + Add')
  return button
}
const partWindow = (name: string): Promise<HTMLElement> => screen.findByRole('region', { name })
/** The session list is read again: the next poll answers. */
const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const nextPoll = (): Promise<void> => pass(POLL_MS)
const recordButton = (): Promise<HTMLElement> =>
  screen.findByRole('button', { name: BENCH_COPY.record.idle })

async function addFromMenu(name: string): Promise<void> {
  fireEvent.click(headerAdd())
  const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
  fireEvent.click(await within(menu).findByRole('button', { name: 'Add', description: name }))
}
async function takeOffFromPicker(): Promise<void> {
  fireEvent.click(await screen.findByRole('button', { name: 'imu' }))
  fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.picker.takeOff }))
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  localStorage.clear()
  chat.streaming = false
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  wire = {
    sessions: [],
    runs: [],
    findings: [],
    create: async () => {
      const started = session({ part_ids: [] })
      wire.sessions = [started]
      return started
    }
  }
  requestMock.mockImplementation(
    async (path: string, options?: unknown) => answer(path, options as RequestOptions) as never
  )
  pageMock.mockImplementation(
    async () => ({ data: wire.findings, meta: { has_next: false, next_cursor: null } }) as never
  )
})

afterEach(() => {
  vi.useRealTimers()
})

describe('BenchScreen: the sessions bar follows every recording', () => {
  it('shows a recording SOL started and the session it leaves, with no press on Record', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    render(<BenchScreen />)
    await recordButton()
    await waitFor(() => expect(runReads()).toBe(1))
    expect(screen.queryByRole('button', { name: /^Recording now/ })).toBeNull()

    // SOL's `bench.record` started a recording: the session list shows it at its next read.
    wire.sessions = [session({ recording })]
    wire.runs = [run(RUNNING)]
    await nextPoll()
    expect(await screen.findByRole('timer')).toHaveTextContent(/^REC/)
    expect(await screen.findByRole('button', { name: /^Recording now/ })).toBeInTheDocument()

    // It ends without the header: SOL stopped it, or the run reached its size limit.
    wire.sessions = [session()]
    wire.runs = [run()]
    await nextPoll()
    expect(await screen.findByRole('button', { name: /^pick and place/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Recording now/ })).toBeNull()
    expect(screen.queryByRole('timer')).toBeNull()
    expect(posts(RUNS_PATH)).toEqual([])
    expect(posts(`${RUNS_PATH}/${RUN_ID}/stop`)).toEqual([])
  })

  it('reads the bar once more after a recording ended by itself, for a run saved a moment late', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session({ recording })]
    wire.runs = [run(RUNNING)]
    render(<BenchScreen />)
    expect(await screen.findByRole('button', { name: /^Recording now/ })).toBeInTheDocument()

    // The session no longer names the recording, but the run still reads running for a moment.
    wire.sessions = [session()]
    await nextPoll()
    expect(screen.getByRole('button', { name: /^Recording now/ })).toBeInTheDocument()

    wire.runs = [run()]
    await nextPoll()
    expect(await screen.findByRole('button', { name: /^pick and place/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Recording now/ })).toBeNull()
    // Then it is quiet: the bar is not read at every read of the session list.
    const settledReads = runReads()
    await nextPoll()
    await nextPoll()
    expect(runReads()).toBe(settledReads)
  })

  it('says in the header’s slot that a recording reached its size limit, and Record waits', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session({ recording })]
    wire.runs = [run(RUNNING)]
    render(<BenchScreen />)
    expect(await screen.findByRole('button', { name: /^Recording now/ })).toBeInTheDocument()

    // The server truncated the run at its size limit: the session no longer names it.
    wire.sessions = [session()]
    wire.runs = [run({ status: 'truncated' })]
    await nextPoll()
    await recordButton()
    // Nothing is said before the runs read shows the run ended.
    expect(screen.queryByText(BENCH_COPY.record.ended.truncated)).toBeNull()
    // A press right away was meant as stop: it starts nothing.
    fireEvent.click(await recordButton())
    await pass(0)
    expect(posts(RUNS_PATH)).toEqual([])

    await pass(POLL_MS / 2)
    expect(await screen.findByText(BENCH_COPY.record.ended.truncated)).toBeInTheDocument()
  })
})

describe('BenchScreen: the ended line leaves at the person’s next act', () => {
  it('drops the ended line when the person opens a recorded session', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session({ recording })]
    wire.runs = [run(RUNNING)]
    render(<BenchScreen />)
    expect(await screen.findByRole('button', { name: /^Recording now/ })).toBeInTheDocument()
    wire.sessions = [session()]
    wire.runs = [run({ status: 'truncated' })]
    await nextPoll()
    await pass(POLL_MS / 2)
    expect(await screen.findByText(BENCH_COPY.record.ended.truncated)).toBeInTheDocument()

    fireEvent.click(await screen.findByRole('button', { name: /^pick and place/ }))
    await partWindow('pick and place')
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    await recordButton()
    expect(screen.queryByText(BENCH_COPY.record.ended.truncated)).toBeNull()
  })

  it('shows the ended line that came while a recorded session was open when the person goes back to live, and the next act drops it', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    const older = run({ id: uuid(201), name: 'older run' })
    wire.sessions = [session({ recording })]
    wire.runs = [run(RUNNING), older]
    render(<BenchScreen />)
    fireEvent.click(await screen.findByRole('button', { name: /^older run/ }))
    await partWindow('older run')

    wire.sessions = [session()]
    wire.runs = [run({ status: 'truncated' }), older]
    await nextPoll()
    await pass(POLL_MS / 2)
    await nextPoll()
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    await recordButton()
    // The run view has no message slot: the line is said now, on the live header.
    expect(screen.getByText(BENCH_COPY.record.ended.truncated)).toBeInTheDocument()

    // The person's next act: the header's + Add.
    const headerAdd = document.querySelector<HTMLElement>('.bench-header__add')
    if (!headerAdd) throw new Error('the header has no + Add')
    fireEvent.click(headerAdd)
    await waitFor(() => expect(screen.queryByText(BENCH_COPY.record.ended.truncated)).toBeNull())
  })
})

describe('BenchScreen: the sessions bar after a SOL turn', () => {
  it('reads the bar again when a SOL turn on the bench ends', async () => {
    seedProject()
    const view = render(<BenchScreen />)
    await waitFor(() => expect(runReads()).toBe(1))
    chat.streaming = true
    view.rerender(<BenchScreen />)
    expect(runReads()).toBe(1)

    wire.runs = [run()]
    chat.streaming = false
    view.rerender(<BenchScreen />)
    expect(await screen.findByRole('button', { name: /^pick and place/ })).toBeInTheDocument()
    expect(runReads()).toBe(2)
  })
})

describe('BenchScreen: add and take-off before the session list is read again', () => {
  const STOP_SESSION = `${SESSIONS_PATH}/${SESSION_ID}/stop`

  it('stops the session of a part that is added and taken straight off again', async () => {
    seedProject()
    render(<BenchScreen />)
    await screen.findByRole('button', { name: BENCH_COPY.empty.title })
    await addFromMenu('imu')
    await partWindow('imu')
    await waitFor(() => expect(posts(SESSIONS_PATH)).toHaveLength(1))

    // No read of the session list has shown the new session yet.
    await takeOffFromPicker()
    await waitFor(() => expect(posts(STOP_SESSION)).toHaveLength(1))
    expect(useBenchLayoutStore.getState().model.items).toEqual([])
  })

  it('starts a part again that was taken off a moment ago', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    wire.sessions = [session()]
    render(<BenchScreen />)
    await partWindow('imu')
    await takeOffFromPicker()
    await waitFor(() => expect(posts(STOP_SESSION)).toHaveLength(1))
    expect(posts(SESSIONS_PATH)).toEqual([])

    // The list still shows the stopped session as active: the start is posted all the same.
    await addFromMenu('imu')
    await waitFor(() =>
      expect(posts(SESSIONS_PATH)).toEqual([
        { mode: 'real', config: { provider: 'parts', part_ids: [IMU] } }
      ])
    )
  })
})

describe('BenchScreen: what can be recorded, and what is connected', () => {
  it('does not offer Record while the connection has sent nothing', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    // The silent board: its session is open, and no packet has resolved a part yet.
    wire.sessions = [session({ part_ids: [], link: 'connected' })]
    render(<BenchScreen />)
    const record = await recordButton()
    expect(await screen.findByText(BENCH_COPY.status.waiting)).toBeInTheDocument()
    expect(record).toHaveAttribute('aria-disabled', 'true')
    expect(record).toHaveAccessibleDescription(BENCH_COPY.record.why)
    fireEvent.click(record)
    expect(posts(RUNS_PATH)).toEqual([])

    wire.sessions = [session({ link: 'streaming' })]
    await nextPoll()
    await waitFor(() => expect(record).not.toHaveAttribute('aria-disabled'))
  })

  it('does not read a dead connection as connected, and starts the part when it is added again', async () => {
    seedProject()
    onBench({ id: IMU, kind: 'part' })
    // The pump finished: the server lists the session as active with its link down.
    wire.sessions = [session({ link: 'disconnected', started_via: 'hardware' })]
    render(<BenchScreen />)
    const record = await recordButton()
    expect(await screen.findByText(BENCH_COPY.status.ended)).toBeInTheDocument()
    expect(screen.queryByText(BENCH_COPY.status.waiting)).toBeNull()
    expect(record).toHaveAttribute('aria-disabled', 'true')

    useShellStore.getState().requestBenchAdd([{ id: IMU, kind: 'part' }])
    await waitFor(() => expect(posts(SESSIONS_PATH)).toHaveLength(1))
  })
})

describe('BenchScreen: "Connect a device…" while a recorded session is shown', () => {
  it('goes back to live and opens the add menu, and never opens it later by itself', async () => {
    seedProject()
    wire.runs = [run()]
    render(<BenchScreen />)
    fireEvent.click(await screen.findByRole('button', { name: /^pick and place/ }))
    await partWindow('pick and place')

    act(() => useShellStore.getState().requestBenchAddMenu())
    expect(await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'pick and place' })).toBeNull()
    expect(headerAdd()).toHaveAttribute('aria-expanded', 'true')

    fireEvent.click(headerAdd())
    expect(screen.queryByRole('dialog', { name: BENCH_COPY.menu.title })).toBeNull()
    fireEvent.click(await screen.findByRole('button', { name: /^pick and place/ }))
    await partWindow('pick and place')
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    await screen.findByRole('button', { name: BENCH_COPY.empty.title })
    expect(screen.queryByRole('dialog', { name: BENCH_COPY.menu.title })).toBeNull()
  })
})

describe('BenchScreen: what a restored bench tells SOL', () => {
  const FINDING = {
    id: uuid(300),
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
  } as Finding

  it('sends no finding notice for the findings that were open already', async () => {
    seedProject()
    // The sidebar was left open, and the stored bench holds a part with an open finding.
    useSolSidebarStore.getState().setOpen(true)
    onBench({ id: IMU, kind: 'part' })
    // The part was put on the bench in an earlier visit, not while this screen watched.
    vi.advanceTimersByTime(60_000)
    wire.sessions = [session()]
    wire.findings = [FINDING]
    render(<BenchScreen />)
    await partWindow('imu')
    await waitFor(() => expect(useBenchFindingFocusStore.getState().tags.size).toBe(1))
    await pass(60_000)

    expect(chat.sendBenchNotice.mock.calls.map((call) => call.slice(0, 2))).toEqual([])
  })
})
