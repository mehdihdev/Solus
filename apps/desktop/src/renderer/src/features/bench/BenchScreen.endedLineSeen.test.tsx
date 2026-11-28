// SOLUSDEV-330 P2 fixes round 5 (entry 501): the line that says a recording of the person's own
// ended by itself counts as seen only once the header's slot draws it (live-bench.md §15). While a
// refusal or the blocked stream holds the slot, the person's act keeps the line; it is drawn when
// the slot frees, and the act after that takes it. A failed part read comes after it (P5B-06). The client is mocked at
// `api.request`; the one realtime source is a stub, so the blocked line can be stood up.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
import type { BenchSession } from '../../lib/api/resources'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import type { SolChat } from '../sol/useSolChat'
import { useShellStore } from '../workspace/shellStore'
import { RECORD_GUARD_MS } from './actions/useBenchRecording'
import type { BenchRealtimeData } from './BenchRealtime'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import type { PartView } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore } from './layout/benchLayoutStore'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
const chat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({ useSolChat: (): SolChat => chat as unknown as SolChat }))
// The one realtime source: ready, with nothing streaming, and blocked when a test says so.
const stream = vi.hoisted(() => ({ blocked: false }))
vi.mock('./BenchRealtime', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./BenchRealtime')>()),
  useBenchRealtime: (project: string): BenchRealtimeData => ({
    project,
    ready: true,
    blocked: stream.blocked,
    clock: 0,
    devices: [],
    receivedAt: 0,
    focused: null,
    events: [],
    eventsFailed: false
  })
}))

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const IMU = uuid(11)
const SESSION_ID = uuid(100)
const OTHER_SESSION = uuid(101)
const RUN_ID = uuid(200)
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`
const STOP_PATH = `/projects/${PROJECT}/bench/runs/${RUN_ID}/stop`
const POLL_MS = 5_000
const COPY = BENCH_COPY.header
const TRUNCATED = BENCH_COPY.record.ended.truncated
const NO_STOP = 'The bench could not stop the recording.'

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

const run = (status: string): Record<string, unknown> => ({
  id: RUN_ID,
  robot_id: null,
  session_id: SESSION_ID,
  name: 'pick and place',
  origin: 'live',
  status,
  started_at: new Date(Date.now() - 180_000).toISOString(),
  ended_at: status === 'running' ? null : new Date().toISOString(),
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
})
const recording = { run_id: RUN_ID, started_at: new Date().toISOString() }

interface Wire {
  sessions: BenchSession[]
  runs: unknown[]
  partsDown: boolean
}
let wire: Wire

type RequestOptions = { method?: string } | undefined

function answer(path: string, options: RequestOptions): unknown {
  if (path.includes('/bench/part-views')) {
    if (wire.partsDown) throw new ApiError(503, 'unavailable', 'The service is not available.')
    return { parts: [IMU_VIEW], complete: true }
  }
  if (path === STOP_PATH) throw new ApiError(409, 'not_stopped', NO_STOP)
  if (path === SESSIONS_PATH) return wire.sessions
  if (path.startsWith(SESSIONS_PATH) && options?.method !== 'POST')
    return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
  if (path.includes('/bench/runs?')) return { runs: wire.runs, next_cursor: null }
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  return []
}

const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const slot = (): HTMLElement => {
  const element = document.querySelector<HTMLElement>('.bench-header__message')
  if (!element) throw new Error('the header has no message slot')
  return element
}
const headerAdd = (): HTMLElement => {
  const button = document.querySelector<HTMLElement>('.bench-header__add')
  if (!button) throw new Error('the header has no + Add')
  return button
}

/** The bench with the person's recording running, as the session list shows it. */
async function benchRecording(): Promise<void> {
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  useBenchLayoutStore.getState().addItems([{ id: IMU, kind: 'part' }], 'menu')
  wire.sessions = [session({ recording })]
  wire.runs = [run('running')]
  render(<BenchScreen />)
  expect(await screen.findByRole('button', { name: /^Recording now/ })).toBeInTheDocument()
}

/** The server truncates the recording: the list stops naming it, and the runs read settles. */
async function truncatedByServer(extraSessions: BenchSession[] = []): Promise<void> {
  wire.sessions = [session(), ...extraSessions]
  wire.runs = [run('truncated')]
  await pass(POLL_MS)
  await pass(POLL_MS / 2)
  await pass(RECORD_GUARD_MS)
}

/** The act after the slot frees draws the line; the act after that takes it. */
async function drawnThenTaken(): Promise<void> {
  await waitFor(() => expect(slot()).toHaveTextContent(TRUNCATED))
  fireEvent.click(headerAdd())
  await waitFor(() => expect(slot()).not.toHaveTextContent(TRUNCATED))
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  localStorage.clear()
  chat.streaming = false
  stream.blocked = false
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  wire = { sessions: [], runs: [], partsDown: false }
  requestMock.mockImplementation(
    async (path: string, options?: unknown) => answer(path, options as RequestOptions) as never
  )
  pageMock.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
})

afterEach(() => {
  vi.useRealTimers()
})

describe('BenchScreen: the ended line counts as seen only once the slot draws it', () => {
  it('keeps the line through the act that clears a refusal holding the slot, and shows it then', async () => {
    await benchRecording()
    // The person's stop is refused: the refusal holds the slot.
    fireEvent.click(screen.getByRole('button', { name: /^REC / }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(NO_STOP))

    await truncatedByServer()
    expect(slot()).toHaveTextContent(NO_STOP)
    expect(screen.queryByText(TRUNCATED)).toBeNull()

    // The person opens the add menu: the refusal leaves, and the line it hid is drawn.
    fireEvent.click(headerAdd())
    await waitFor(() => expect(screen.queryByText(NO_STOP)).toBeNull())
    await drawnThenTaken()
  })

  // P5B-06 (decision 35): the slot's order puts the failed part read after the ended line (and
  // after the stale list), so the ended line is drawn over it and the failed read follows.
  it('draws the line over a failed part read, which takes the slot once the act took the line', async () => {
    await benchRecording()
    // The same read of the list shows one more session: the part views are read again, and fail.
    wire.partsDown = true
    await truncatedByServer([session({ id: OTHER_SESSION, part_ids: [], device_ids: [] })])
    await drawnThenTaken()
    await waitFor(() => expect(slot()).toHaveTextContent(COPY.loadFailed))
    expect(screen.getByRole('button', { name: COPY.retry })).toBeInTheDocument()
  })

  it('keeps the line while the blocked stream holds the slot, and shows it once the stream is let through', async () => {
    await benchRecording()
    stream.blocked = true
    await truncatedByServer()
    expect(slot()).toHaveTextContent(COPY.blocked)

    fireEvent.click(headerAdd())
    fireEvent.click(headerAdd())
    expect(slot()).toHaveTextContent(COPY.blocked)

    stream.blocked = false
    await pass(POLL_MS)
    await drawnThenTaken()
  })
})

describe('BenchScreen: a line that arrives over a shown ended line does not take it (entry 601)', () => {
  // P5B-06 (decision 35): a failed part read comes after the ended line in the slot's order.
  it('keeps the ended line on screen through a part read that fails after it', async () => {
    await benchRecording()
    await truncatedByServer()
    await waitFor(() => expect(slot()).toHaveTextContent(TRUNCATED))

    // The next read of the list shows one more session: the part views are read again, and fail.
    wire.partsDown = true
    wire.sessions = [session(), session({ id: OTHER_SESSION, part_ids: [], device_ids: [] })]
    await pass(POLL_MS)
    await waitFor(() =>
      expect(
        requestMock.mock.calls.filter(([path]) => path.includes('/bench/part-views')).length
      ).toBeGreaterThan(1)
    )
    await pass(0)
    expect(slot()).toHaveTextContent(TRUNCATED)

    fireEvent.click(headerAdd())
    await waitFor(() => expect(slot()).toHaveTextContent(COPY.loadFailed))
  })

  // P11-A item 6: an empty bench is one add button; the ended line is not said there, and the
  // person's next act takes it, so a part added after it does not bring back a stale line.
  it('says nothing of a recording that ended while the bench was empty, and does not bring it back', async () => {
    useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
    wire.sessions = [session({ recording })]
    wire.runs = [run('running')]
    render(<BenchScreen />)
    await waitFor(() =>
      expect(requestMock.mock.calls.some(([path]) => path === SESSIONS_PATH)).toBe(true)
    )
    await truncatedByServer()
    expect(screen.queryByText(TRUNCATED)).toBeNull()

    fireEvent.click(headerAdd())
    act(() => {
      useBenchLayoutStore.getState().addItems([{ id: IMU, kind: 'part' }], 'sol')
    })
    await pass(0)
    expect(screen.queryByText(TRUNCATED)).toBeNull()
  })

  it('shows the ended line again once a stream blocked after it is let through', async () => {
    await benchRecording()
    await truncatedByServer()
    await waitFor(() => expect(slot()).toHaveTextContent(TRUNCATED))

    stream.blocked = true
    await pass(POLL_MS)
    await waitFor(() => expect(slot()).toHaveTextContent(COPY.blocked))

    stream.blocked = false
    await pass(POLL_MS)
    await drawnThenTaken()
  })
})
