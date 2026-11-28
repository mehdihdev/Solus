// SOLUSDEV-330 P5B-06 (decision 35): a read of the session list that fails after a good one with a
// failure that can pass empties nothing. The picker, the windows, Record and the sockets stay as
// the last good read gave them, and the header's slot says `Reconnecting · last update N s ago`
// until the next good read (live-bench.md §3, §7, §9, §15). A 401, 403 or 404 keeps nothing. The
// client is mocked at `api.request`; the sockets and the camera's capture are stand-ins.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
import type { BenchSession } from '../../lib/api/resources'
import { useAuthStore } from '../../store/authStore'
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
import { useCameraStreamStore } from './media/cameraStreamStore'
import type { CameraStreamInput, CameraStreamState } from './media/useCameraStream'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
const chat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({ useSolChat: (): SolChat => chat as unknown as SolChat }))
/** Each session's socket: when it opened and closed. A socket answers at once unless `silent`. */
const sockets = vi.hoisted(() => ({
  opened: [] as string[],
  closed: [] as string[],
  silent: false
}))
vi.mock('./benchStream', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./benchStream')>()),
  connectBenchStream: (options: { session: string; receive: (devices: never[]) => void }) => {
    sockets.opened.push(options.session)
    if (!sockets.silent) queueMicrotask(() => options.receive([]))
    return () => {
      sockets.closed.push(options.session)
    }
  }
}))
// A camera's capture: live, with no browser camera behind it.
vi.mock('./media/useCameraStream', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./media/useCameraStream')>()),
  useCameraStream: (input: CameraStreamInput): CameraStreamState => ({
    stream: null,
    phase: input.deviceId === null ? 'no_pick' : 'live',
    link: null,
    fps: null,
    width: null,
    height: null,
    behindMs: null,
    lastFrameAt: null,
    recording: false,
    encoderFailed: false
  })
}))

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const IMU = uuid(11)
const ELBOW = uuid(12)
const CAM_A = uuid(31)
const CAM_B = uuid(32)
const SESSION_ID = uuid(100)
const ELBOW_SESSION = uuid(101)
const CAM_SESSION = uuid(130)
const RUN_ID = uuid(200)
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`
const PART_VIEWS = '/bench/part-views'
const OWN_RUN_ID = uuid(201)
const RUNS_PATH = `/projects/${PROJECT}/bench/runs`
const STOP_PATH = `${RUNS_PATH}/${RUN_ID}/stop`
const OWN_STOP_PATH = `${RUNS_PATH}/${OWN_RUN_ID}/stop`
const POLL_MS = 5_000
const COPY = BENCH_COPY.header
const NOT_RECORDING = 'This session is not recording.'
const STALE_LINE = /^Reconnecting · last update (\d+) s ago$/

const LINK = {
  source: 'usb',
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

function bsslView(id: string, name: string, display: string): PartView {
  return {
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
        name: `${name}.value`,
        unit: null,
        display,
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
}
const VIEWS = [
  bsslView(IMU, 'imu', 'plot'),
  bsslView(ELBOW, 'elbow', 'plot'),
  bsslView(CAM_A, 'front_cam', 'video'),
  bsslView(CAM_B, 'rear_cam', 'video')
]

function bsslSession(extra: Partial<BenchSession> = {}): BenchSession {
  return {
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
    links: [LINK] as unknown as BenchSession['links'],
    mine: true,
    started_via: 'bench',
    recording: null,
    ...extra
  }
}
const recording = { run_id: RUN_ID, started_at: new Date().toISOString() }
const RUNNING_RUN = {
  id: RUN_ID,
  robot_id: null,
  session_id: SESSION_ID,
  name: 'pick and place',
  origin: 'live',
  status: 'running',
  started_at: new Date().toISOString(),
  ended_at: null,
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
}
/** The recording the header's own Record starts: the session list never shows it here. */
const OWN_RUN = { ...RUNNING_RUN, id: OWN_RUN_ID, name: 'imu' }

interface Wire {
  sessions: BenchSession[]
  runs: unknown[]
  /** What a read of the session list throws, else null (it answers `sessions`). */
  listDown: Error | null
  partsDown: boolean
}
let wire: Wire

type RequestOptions = { method?: string; body?: unknown } | undefined

function bsslSessionsAnswer(path: string, post: boolean): unknown {
  if (path === SESSIONS_PATH && post)
    return bsslSession({ id: ELBOW_SESSION, part_ids: [ELBOW], device_ids: ['usb/elbow'] })
  if (path === SESSIONS_PATH) {
    if (wire.listDown !== null) throw wire.listDown
    return wire.sessions
  }
  return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
}

/** The runs routes: Record's start and the take-off's stop answer `OWN_RUN`; RUN_ID's stop is
 *  refused. */
function bsslRunsAnswer(path: string, post: boolean): unknown {
  if (path === STOP_PATH) throw new ApiError(409, 'not_recording', NOT_RECORDING)
  if (path === RUNS_PATH && post) return OWN_RUN
  if (path === OWN_STOP_PATH)
    return { ...OWN_RUN, status: 'completed', ended_at: OWN_RUN.started_at }
  return path.includes('/bench/runs?') ? { runs: wire.runs, next_cursor: null } : []
}

function bsslAnswer(path: string, options: RequestOptions): unknown {
  if (path.includes(PART_VIEWS)) {
    if (wire.partsDown) throw new ApiError(503, 'unavailable', 'The service is not available.')
    return { parts: VIEWS, complete: true }
  }
  if (path.startsWith(RUNS_PATH)) return bsslRunsAnswer(path, options?.method === 'POST')
  if (path.startsWith(SESSIONS_PATH)) return bsslSessionsAnswer(path, options?.method === 'POST')
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const bsslPass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
function bsslSlot(): HTMLElement {
  const element = document.querySelector<HTMLElement>('.bench-header__message')
  if (!element) throw new Error('the header has no message slot')
  return element
}
/** The seconds the stale line counts, else null when the slot shows no stale line. */
function bsslStaleSeconds(): number | null {
  const text = bsslSlot().querySelector('.bench-header__message-text')?.textContent ?? ''
  const match = STALE_LINE.exec(text)
  return match === null ? null : Number(match[1])
}
function bsslReads(path: string): number {
  return requestMock.mock.calls.filter(
    ([called, options]) => called.includes(path) && (options as RequestOptions)?.method !== 'POST'
  ).length
}
function bsslPosts(path: string): unknown[] {
  return requestMock.mock.calls
    .filter(
      ([called, options]) => called === path && (options as RequestOptions)?.method === 'POST'
    )
    .map(([, options]) => (options as RequestOptions)?.body)
}
function bsslHeaderAdd(): HTMLElement {
  const button = document.querySelector<HTMLElement>('.bench-header__add')
  if (!button) throw new Error('the header has no + Add')
  return button
}
const bsslRegion = (name: string): Promise<HTMLElement> => screen.findByRole('region', { name })

/** The bench with these items, drawn once the list answered. */
async function bsslOpen(...items: BenchItemInput[]): Promise<void> {
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  if (items.length > 0) useBenchLayoutStore.getState().addItems(items, 'menu')
  render(<BenchScreen />)
  await bsslPass(0)
}

/** The next read of the list fails with `error`. */
async function bsslListFails(error: Error = new Error('Failed to fetch')): Promise<void> {
  wire.listDown = error
  await bsslPass(POLL_MS + 100)
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  localStorage.clear()
  chat.streaming = false
  sockets.opened.length = 0
  sockets.closed.length = 0
  sockets.silent = false
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  useCameraStreamStore.setState({ entries: {} })
  benchSampleRing.reset()
  useAuthStore.setState({ accessToken: 'bench-token' })
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  wire = { sessions: [bsslSession()], runs: [], listDown: null, partsDown: false }
  requestMock.mockImplementation(
    async (path: string, options?: unknown) => bsslAnswer(path, options as RequestOptions) as never
  )
  pageMock.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      enumerateDevices: async () => [
        { kind: 'videoinput', deviceId: 'cam-front', label: 'USB camera', groupId: 'g' }
      ]
    }
  })
})

afterEach(() => {
  useAuthStore.setState({ accessToken: null })
  vi.useRealTimers()
})

describe('BenchScreen: the last good session list, marked stale', () => {
  it('keeps the picker, the windows, Record and the sockets, and counts the line up', async () => {
    await bsslOpen({ id: IMU, kind: 'part' })
    await bsslRegion(BENCH_COPY.window.titles.topology)
    await bsslRegion(BENCH_COPY.window.titles.datacheck)
    expect(bsslStaleSeconds()).toBeNull()
    const viewReads = bsslReads(PART_VIEWS)

    await bsslListFails()
    await waitFor(() => expect(bsslStaleSeconds()).not.toBeNull())
    expect(screen.getByRole('button', { name: 'imu' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: BENCH_COPY.window.titles.topology })).toBeVisible()
    expect(screen.getByRole('region', { name: BENCH_COPY.window.titles.datacheck })).toBeVisible()
    expect(screen.getByRole('region', { name: 'imu' })).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.status.waiting)).toBeInTheDocument()
    const record = screen.getByRole('button', { name: BENCH_COPY.record.idle })
    expect(record).not.toHaveAttribute('aria-disabled')
    // One fixed spoken line; the counting text is hidden from the reader.
    expect(within(bsslSlot()).getByRole('status')).toHaveTextContent(COPY.staleSpoken)

    const first = bsslStaleSeconds() ?? 0
    await bsslPass(3_000)
    expect(bsslStaleSeconds()).toBeGreaterThanOrEqual(first + 3)
    // The list is the same list: its sockets stay open and the part views are not read again.
    expect(sockets.opened).toEqual([SESSION_ID])
    expect(sockets.closed).toEqual([])
    expect(bsslReads(PART_VIEWS)).toBe(viewReads)
  })

  it('takes the line away at the next good read, which shows the new list', async () => {
    await bsslOpen({ id: IMU, kind: 'part' })
    await bsslRegion(BENCH_COPY.window.titles.topology)
    await bsslListFails()
    await waitFor(() => expect(bsslStaleSeconds()).not.toBeNull())

    wire.listDown = null
    wire.sessions = [bsslSession({ status: 'ended', link: 'disconnected', links: [] })]
    await bsslPass(POLL_MS)
    await waitFor(() => expect(bsslStaleSeconds()).toBeNull())
    expect(await screen.findByText(BENCH_COPY.status.ended)).toBeInTheDocument()
    expect(bsslSlot().textContent).toBe('')
  })

  it('shows no line with nothing on the bench', async () => {
    await bsslOpen()
    await screen.findByRole('button', { name: BENCH_COPY.empty.title })
    await bsslListFails()
    await bsslPass(3_000)
    expect(bsslReads(SESSIONS_PATH)).toBeGreaterThanOrEqual(2)
    expect(bsslSlot().textContent).toBe('')
  })

  it('stands in for the reconnecting line while the sockets are down too', async () => {
    sockets.silent = true
    await bsslOpen({ id: IMU, kind: 'part' })
    await waitFor(() => expect(bsslSlot()).toHaveTextContent(COPY.reconnecting))

    await bsslListFails()
    await waitFor(() => expect(bsslStaleSeconds()).not.toBeNull())
    expect(screen.queryByText(COPY.reconnecting)).toBeNull()
  })

  it('keeps nothing on a 403: no stale screen, the windows the list gave go', async () => {
    await bsslOpen({ id: IMU, kind: 'part' })
    await bsslRegion(BENCH_COPY.window.titles.topology)

    await bsslListFails(new ApiError(403, 'forbidden', 'You are not a member of this project.'))
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: BENCH_COPY.window.titles.topology })).toBeNull()
    )
    expect(screen.queryByRole('button', { name: 'imu' })).toBeNull()
    expect(bsslStaleSeconds()).toBeNull()
    expect(sockets.closed).toEqual([SESSION_ID])
  })
})

describe('BenchScreen: acting while the session list is stale', () => {
  it('posts the start of an add the stale list says is carried, and shows stale over a failed part read', async () => {
    // The stale list's session carries the elbow too: a fresh list would start nothing.
    wire.sessions = [bsslSession({ part_ids: [IMU, ELBOW], device_ids: ['usb/imu', 'usb/elbow'] })]
    await bsslOpen({ id: IMU, kind: 'part' })
    await bsslRegion('imu')
    await bsslListFails()
    await waitFor(() => expect(bsslStaleSeconds()).not.toBeNull())

    // The service is down: the part views read after the start fails as well.
    wire.partsDown = true
    fireEvent.click(bsslHeaderAdd())
    const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
    fireEvent.click(await within(menu).findByRole('button', { name: 'Add', description: 'elbow' }))
    await waitFor(() =>
      expect(bsslPosts(SESSIONS_PATH)).toEqual([
        { mode: 'real', config: { provider: 'parts', part_ids: [ELBOW] } }
      ])
    )
    await bsslPass(100)
    expect(bsslStaleSeconds()).not.toBeNull()
    expect(screen.queryByText(COPY.loadFailed)).toBeNull()

    // The list is read again: the failed part read takes the slot, with its Retry.
    wire.listDown = null
    await bsslPass(POLL_MS)
    await waitFor(() => expect(bsslSlot()).toHaveTextContent(COPY.loadFailed))
    expect(within(bsslSlot()).getByRole('button', { name: COPY.retry })).toBeInTheDocument()
  })

  it('shows the refusal of a Stop the server refuses while stale', async () => {
    wire.sessions = [bsslSession({ recording })]
    wire.runs = [RUNNING_RUN]
    await bsslOpen({ id: IMU, kind: 'part' })
    const timer = await screen.findByRole('button', { name: /^REC / })
    await bsslListFails()
    await waitFor(() => expect(bsslStaleSeconds()).not.toBeNull())
    // The last good list still shows the recording: its timer stays.
    expect(screen.getByRole('button', { name: /^REC / })).toBe(timer)

    fireEvent.click(timer)
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(NOT_RECORDING))
    expect(bsslPosts(STOP_PATH)).toHaveLength(1)
  })

  it('asks before taking a recorded camera off, from the last good list', async () => {
    const cameras = bsslSession({
      id: CAM_SESSION,
      provider: 'local_media',
      label: 'cameras',
      device_ids: ['usb/front_cam', 'usb/rear_cam'],
      subject: { kind: 'part', root_id: CAM_A, name: 'cameras', part_ids: [CAM_A, CAM_B] },
      part_ids: [CAM_A, CAM_B],
      links: [],
      recording: { ...recording }
    })
    wire.sessions = [cameras]
    wire.runs = [{ ...RUNNING_RUN, session_id: CAM_SESSION }]
    await bsslOpen({ id: CAM_A, kind: 'part' }, { id: CAM_B, kind: 'part' })
    await bsslRegion(BENCH_COPY.camera.group(2))
    await bsslListFails()
    await waitFor(() => expect(bsslStaleSeconds()).not.toBeNull())

    fireEvent.click(screen.getByRole('button', { name: 'front_cam and rear_cam' }))
    fireEvent.click(
      await screen.findByRole('button', {
        name: BENCH_COPY.picker.takeOff,
        description: 'front_cam'
      })
    )
    const question = await screen.findByText(BENCH_COPY.takeOff.cameraRecorded('front_cam'))
    const confirm = question.closest<HTMLElement>('[role="dialog"]') as HTMLElement
    fireEvent.click(within(confirm).getByRole('button', { name: BENCH_COPY.takeOff.cancel }))
    expect(useBenchLayoutStore.getState().model.items.map((item) => item.id)).toEqual([
      CAM_A,
      CAM_B
    ])
    expect(bsslPosts(`${SESSIONS_PATH}/${CAM_SESSION}/stop`)).toEqual([])
  })
})

// SOLUSDEV-330 P5b D13 (rulings H1.4, H1.7): straight after Record, with the pre-Record list kept on
// screen, the take-off asks from the header's own recording, laid over the list.
describe('BenchScreen: a take-off after Record while the list is stale', () => {
  /** Record pressed and answered, then the list read fails: the pre-Record list stays shown. */
  async function bsslRecordThenStale(): Promise<void> {
    fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.record.idle }))
    await screen.findByRole('button', { name: /^REC / })
    await bsslListFails()
    await waitFor(() => expect(bsslStaleSeconds()).not.toBeNull())
    expect(screen.getByRole('button', { name: /^REC / })).toBeInTheDocument()
  }
  /** Takes `part` off from the picker; the confirm that asks `question`. */
  async function bsslTakeOff(picker: string, part: string, question: string): Promise<HTMLElement> {
    fireEvent.click(screen.getByRole('button', { name: picker }))
    fireEvent.click(
      await screen.findByRole('button', { name: BENCH_COPY.picker.takeOff, description: part })
    )
    const asked = await screen.findByText(question)
    return asked.closest<HTMLElement>('[role="dialog"]') as HTMLElement
  }
  const callIndex = (path: string): number =>
    requestMock.mock.calls.findIndex(
      ([called, options]) => called === path && (options as RequestOptions)?.method === 'POST'
    )

  it('asks before taking a camera off that the header records, and Keep it keeps it', async () => {
    wire.sessions = [
      bsslSession({
        id: CAM_SESSION,
        provider: 'local_media',
        label: 'cameras',
        device_ids: ['usb/front_cam', 'usb/rear_cam'],
        subject: { kind: 'part', root_id: CAM_A, name: 'cameras', part_ids: [CAM_A, CAM_B] },
        part_ids: [CAM_A, CAM_B],
        links: []
      })
    ]
    await bsslOpen({ id: CAM_A, kind: 'part' }, { id: CAM_B, kind: 'part' })
    await bsslRegion(BENCH_COPY.camera.group(2))
    await bsslRecordThenStale()
    expect(bsslPosts(RUNS_PATH)).toEqual([{ session_ids: [CAM_SESSION], name: 'cameras' }])

    const question = BENCH_COPY.takeOff.cameraRecorded('front_cam')
    const confirm = await bsslTakeOff('front_cam and rear_cam', 'front_cam', question)
    fireEvent.click(within(confirm).getByRole('button', { name: BENCH_COPY.takeOff.cancel }))
    expect(screen.queryByText(question)).toBeNull()
    expect(useBenchLayoutStore.getState().model.items.map((item) => item.id)).toEqual([
      CAM_A,
      CAM_B
    ])
    expect(bsslPosts(`${SESSIONS_PATH}/${CAM_SESSION}/stop`)).toEqual([])
    expect(bsslPosts(OWN_STOP_PATH)).toEqual([])
  })

  it("asks with the last connection's line, and Take it off stops the run before the session", async () => {
    await bsslOpen({ id: IMU, kind: 'part' })
    await bsslRegion('imu')
    await bsslRecordThenStale()

    const confirm = await bsslTakeOff('imu', 'imu', BENCH_COPY.takeOff.body('imu'))
    expect(confirm).toHaveTextContent(BENCH_COPY.takeOff.last)
    fireEvent.click(within(confirm).getByRole('button', { name: BENCH_COPY.takeOff.confirm }))

    const sessionStop = `${SESSIONS_PATH}/${SESSION_ID}/stop`
    await waitFor(() => expect(bsslPosts(sessionStop)).toHaveLength(1))
    expect(bsslPosts(OWN_STOP_PATH)).toHaveLength(1)
    expect(callIndex(OWN_STOP_PATH)).toBeLessThan(callIndex(sessionStop))
    expect(useBenchLayoutStore.getState().model.items).toEqual([])
  })
})
